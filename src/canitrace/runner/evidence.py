"""The run manifest and the evidence index of one run (ADR-0009, ADR-0012)."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canitrace.documents import DocumentError, canonical_json, digest, validate
from canitrace.rubric import DEFAULT_API
from canitrace.runner.plan import JOURNAL_FILE, OTLP_FILES, RunSpec

Doc = dict[str, Any]

MANIFEST_FILE = "manifest.json"
INDEX_FILE = "evidence-index.json"
STDOUT_FILE = "stdout.txt"
STDERR_FILE = "stderr.txt"
DIFF_FILE = "filesystem-diff.txt"
SIDECAR_LOG_FILE = "obi-log.txt"
"""The OBI sidecar's console output, for layer OBI (ADR-0021)."""
LOCK_DIR = "lock"

JSON_LINES = "application/x-ndjson"
TEXT = "text/plain"


@dataclass(frozen=True)
class Entry:
    """One captured file: its path in the run directory, evidence kind and media type."""

    path: str
    kind: str
    media_type: str


def run_entries(lock_name: str, *, sidecar: bool = False) -> list[Entry]:
    """Every file a completed run leaves behind, whether or not anything was written to it."""
    return [
        *(Entry(name, f"otlp-{signal}", JSON_LINES) for signal, name in OTLP_FILES.items()),
        Entry(JOURNAL_FILE, "mock-journal", JSON_LINES),
        Entry(STDOUT_FILE, "stdout", TEXT),
        Entry(STDERR_FILE, "stderr", TEXT),
        Entry(DIFF_FILE, "filesystem-diff", TEXT),
        Entry(f"{LOCK_DIR}/{lock_name}", "lockfile", TEXT),
        *([Entry(SIDECAR_LOG_FILE, "sidecar-log", TEXT)] if sidecar else []),
    ]


@dataclass(frozen=True)
class Harness:
    version: str
    commit: str
    dirty: bool


@dataclass(frozen=True)
class SubjectImage:
    """What ``docker image inspect`` says about the subject image."""

    id: str
    os: str
    arch: str
    command: tuple[str, ...] = ()
    """Its entrypoint followed by its command, as the image configures them."""


def scenario_document(spec: RunSpec) -> Doc:
    """The manifest's scenario: id and version, and the API unless it is the default."""
    scenario: Doc = {"id": spec.scenario_id, "version": spec.scenario_version}
    if spec.scenario_api != DEFAULT_API:
        scenario["api"] = spec.scenario_api
    return scenario


def build_manifest(
    spec: RunSpec,
    *,
    created_at: str,
    harness: Harness,
    image: SubjectImage,
    mock_version: str,
    script_sha256: str,
    lock_sha256: str,
    sidecar: Doc | None = None,
) -> Doc:
    """The run manifest, validated. Raises DocumentError.

    ``sidecar`` is what runs next to the subject in layer OBI: the pinned image by digest, the
    configuration it is given (ADR-0021) and the capabilities it runs with. The layer's declared
    start command and bootstrap file, when the spec has them, are recorded as ``start`` and
    ``files`` (ADR-0029).
    """
    manifest: Doc = {
        "schema": "canitrace.run-manifest/1",
        "run_id": spec.run_id,
        "created_at": created_at,
        "harness": {"version": harness.version, "commit": harness.commit, "dirty": harness.dirty},
        "subject": {
            "id": spec.subject_id,
            "language": spec.subject_language,
            "package": spec.subject_package.document(),
        },
        "layer": {
            "id": spec.layer_id,
            "packages": [p.document() for p in spec.layer_packages],
            "config": dict(spec.layer_config),
            **({} if spec.layer_start is None else {"start": spec.layer_start}),
            **({"files": [f.document() for f in spec.layer_files]} if spec.layer_files else {}),
            **({} if sidecar is None else {"sidecar": sidecar}),
        },
        "scenario": scenario_document(spec),
        "mock": {"version": mock_version, "script_sha256": script_sha256},
        "environment": {
            "image_digest": image.id,
            "runtime": {"name": spec.runtime_name, "version": spec.runtime_version},
            "os": image.os,
            "arch": image.arch,
        },
        "lock": {"format": spec.lock_format, "sha256": lock_sha256},
        "repeat": {"index": spec.repeat_index, "of": spec.repeat_of},
    }
    validate(manifest)
    return manifest


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def build_index(
    run_dir: Path,
    entries: Sequence[Entry],
    *,
    manifest: Doc,
    started_at: str,
    finished_at: str,
    exit_code: int,
    timed_out: bool,
) -> Doc:
    """The evidence index over ``entries``, sorted by path, validated. Raises DocumentError.

    Every entry must exist; an empty file is listed with size 0, so "nothing emitted" is
    evidence too.
    """
    paths = [entry.path for entry in entries]
    if len(set(paths)) != len(paths):
        raise DocumentError(["artifact paths must be unique"])
    artifacts = [
        {
            "path": entry.path,
            "kind": entry.kind,
            "media_type": entry.media_type,
            "size_bytes": (run_dir / entry.path).stat().st_size,
            "sha256": _file_sha256(run_dir / entry.path),
        }
        for entry in sorted(entries, key=lambda e: e.path)
    ]
    index: Doc = {
        "schema": "canitrace.evidence-index/1",
        "manifest_sha256": digest(manifest),
        "started_at": started_at,
        "finished_at": finished_at,
        "exit": {"code": exit_code, "timed_out": timed_out},
        "artifacts": artifacts,
    }
    validate(index)
    return index


def write_document(path: Path, document: Doc) -> None:
    """Write a validated document in canonical form. Never overwrites."""
    with path.open("xb") as f:
        f.write(canonical_json(document))
