"""Committed results: the versioned documents the site is built from (ADR-0014).

One entry per subject, layer and scenario version, copied from a measurement (ADR-0013)::

    results/<subject>/<layer>/<scenario>.v<version>/
        result.json                         canitrace.result/1
        repeats/<n>/manifest.json           canitrace.run-manifest/1 of repeat n
        repeats/<n>/evidence-index.json     canitrace.evidence-index/1 of repeat n

The manifests and evidence indexes say what each repeat ran (packages, image, lock, mock) and
tie the result to its evidence: the digest of index ``n`` is the result's evidence digest ``n``,
and the index names the digest of its manifest. Raw evidence (OTLP, logs, console output) is
never committed here; it is named only by those digests and stored as one bundle per run, named
by the same digest, outside git (``canitrace.evidence``, ADR-0024).

Every document must validate, be in canonical form (results are never edited by hand) and come
from a clean checkout. Loading refuses an entry otherwise.
"""

import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from canitrace.documents import DocumentError, canonical_json, digest, validate

Doc = dict[str, Any]

RESULT_FILE = "result.json"
REPEATS_DIR = "repeats"
MANIFEST_FILE = "manifest.json"
INDEX_FILE = "evidence-index.json"
# Manifest fields that differ between the repeats of one measurement (ADR-0010).
PER_RUN_FIELDS = ("run_id", "created_at", "repeat")


class ResultsError(ValueError):
    """A committed result entry is invalid or does not fit together."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Entry:
    """One committed result with the manifest and evidence index of each repeat."""

    directory: Path
    result: Doc
    manifests: tuple[Doc, ...]
    indexes: tuple[Doc, ...]

    @property
    def subject_id(self) -> str:
        return cast(str, self.result["subject"]["id"])

    @property
    def layer(self) -> str:
        return cast(str, self.result["layer"])

    @property
    def scenario(self) -> tuple[str, int]:
        scenario = self.result["scenario"]
        return cast(str, scenario["id"]), cast(int, scenario["version"])

    @property
    def result_sha256(self) -> str:
        return digest(self.result)


def entry_path(root: Path, result: Doc) -> Path:
    scenario = result["scenario"]
    return (
        root
        / result["subject"]["id"]
        / result["layer"]
        / (f"{scenario['id']}.v{scenario['version']}")
    )


def _read(path: Path, kind: str) -> Doc:
    try:
        data = path.read_bytes()
        document = json.loads(data)
        found = validate(document)
    except (OSError, ValueError) as error:
        raise ResultsError([f"{path}: {error}"]) from error
    if found != kind:
        raise ResultsError([f"{path}: a {found} document, not a {kind}"])
    if data != canonical_json(document):
        raise ResultsError([f"{path}: not in canonical form; results are never edited by hand"])
    return cast(Doc, document)


def _without_run_fields(manifest: Doc) -> Doc:
    return {k: v for k, v in manifest.items() if k not in PER_RUN_FIELDS}


def _problems(
    directory: Path, result: Doc, manifests: list[Doc], indexes: list[Doc], root: Path | None
) -> list[str]:
    problems: list[str] = []
    if root is not None and directory.resolve() != entry_path(root, result).resolve():
        problems.append(f"{directory}: expected at {entry_path(root, result)}")
    evidence = cast(list[str], result["inputs"]["evidence"])
    for number, (manifest, index) in enumerate(zip(manifests, indexes, strict=True)):
        where = f"{directory}/{REPEATS_DIR}/{number}"
        if digest(index) != evidence[number]:
            problems.append(f"{where}: evidence index is not the result's evidence {number}")
        if index["manifest_sha256"] != digest(manifest):
            problems.append(f"{where}: evidence index names another manifest")
        if manifest["repeat"] != {"index": number, "of": len(evidence)}:
            problems.append(f"{where}: manifest is not repeat {number} of {len(evidence)}")
        if manifest["harness"]["dirty"]:
            problems.append(f"{where}: measured from a checkout with uncommitted changes")
        subject = manifest["subject"]
        expected = (result["subject"], result["layer"], result["scenario"])
        found = (
            {
                "id": subject["id"],
                "language": subject["language"],
                "version": subject["package"]["version"],
            },
            manifest["layer"]["id"],
            manifest["scenario"],
        )
        if found != expected:
            problems.append(f"{where}: manifest is of another subject, layer or scenario")
    if len({canonical_json(_without_run_fields(m)) for m in manifests}) > 1:
        problems.append(f"{directory}: repeats differ beyond run id, time and repeat")
    return problems


def load_entry(directory: Path, root: Path | None) -> Entry:
    """One entry, validated and checked to fit together. Raises ResultsError.

    With ``root``, the entry must also sit where its subject, layer and scenario place it.
    """
    result = _read(directory / RESULT_FILE, "result")
    repeats = len(result["inputs"]["evidence"])
    wanted = [RESULT_FILE] + [
        f"{REPEATS_DIR}/{n}/{name}" for n in range(repeats) for name in (INDEX_FILE, MANIFEST_FILE)
    ]
    found = [p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()]
    if sorted(found) != sorted(wanted):
        unexpected = sorted(set(found) - set(wanted))
        absent = sorted(set(wanted) - set(found))
        raise ResultsError([f"{directory}: unexpected files {unexpected}, missing {absent}"])
    manifests = [
        _read(directory / REPEATS_DIR / str(n) / MANIFEST_FILE, "run-manifest")
        for n in range(repeats)
    ]
    indexes = [
        _read(directory / REPEATS_DIR / str(n) / INDEX_FILE, "evidence-index")
        for n in range(repeats)
    ]
    problems = _problems(directory, result, manifests, indexes, root)
    if problems:
        raise ResultsError(problems)
    return Entry(directory, result, tuple(manifests), tuple(indexes))


def load_results(root: Path) -> list[Entry]:
    """Every entry under ``root``, sorted by subject, layer and scenario. Raises ResultsError."""
    if not root.is_dir():
        raise ResultsError([f"{root}: no results directory"])
    entries = [load_entry(p.parent, root) for p in sorted(root.glob(f"*/*/*/{RESULT_FILE}"))]
    stray = sorted(
        str(p)
        for p in root.rglob("*")
        if p.is_file() and not any(p.is_relative_to(e.directory) for e in entries)
    )
    if stray:
        raise ResultsError([f"files outside any result entry: {stray}"])
    return sorted(entries, key=lambda e: (e.subject_id, e.layer, e.scenario))


# --- adding a measurement -----------------------------------------------------------------


def runs(measurement: Path) -> Iterable[Path]:
    """The run directories of a measurement."""
    return (p.parent for p in measurement.glob(f"*/{MANIFEST_FILE}"))


def add_measurement(measurement: Path, root: Path, *, replace: bool = False) -> Entry:
    """Copy a measurement's result, manifests and evidence indexes into ``root``.

    The files are copied byte for byte, never rewritten, and the new entry is loaded with every
    check of ``load_entry`` before this returns. An existing entry is kept unless ``replace``.
    """
    try:
        result = json.loads((measurement / RESULT_FILE).read_bytes())
        validate(result)
    except (OSError, ValueError, DocumentError) as error:
        raise ResultsError([f"{measurement / RESULT_FILE}: {error}"]) from error
    by_repeat: dict[int, Path] = {}
    for run in runs(measurement):
        manifest = json.loads((run / MANIFEST_FILE).read_bytes())
        by_repeat[cast(int, manifest["repeat"]["index"])] = run
    repeats = len(result["inputs"]["evidence"])
    if sorted(by_repeat) != list(range(repeats)):
        raise ResultsError([f"{measurement}: runs of repeats {sorted(by_repeat)}, need {repeats}"])

    target = entry_path(root, result)
    if target.exists() and not replace:
        raise ResultsError([f"{target} already exists"])
    staging = target.with_name(target.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    (staging / REPEATS_DIR).mkdir(parents=True)
    shutil.copyfile(measurement / RESULT_FILE, staging / RESULT_FILE)
    for number, run in sorted(by_repeat.items()):
        (staging / REPEATS_DIR / str(number)).mkdir()
        for name in (MANIFEST_FILE, INDEX_FILE):
            shutil.copyfile(run / name, staging / REPEATS_DIR / str(number) / name)
    try:
        load_entry(staging, None)
    except ResultsError:
        shutil.rmtree(staging)
        raise
    # Only a measurement that loads replaces the entry: a refused one leaves it as it was.
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)
    return load_entry(target, root)
