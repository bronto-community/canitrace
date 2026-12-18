"""Measure one subject, layer and scenario end to end (ADR-0013).

Build the subject image (cached by content), run it ``repeats`` times through the sandbox runner,
check that each run went as scripted and that evidence which must be byte-stable is, then score
all repeats into one ``canitrace.result/1``. The layout under ``out``::

    <subject>/<layer>/<scenario>.v<version>/
        <run_id>/...        one evidence directory per repeat (ADR-0012)
        result.json         the validated, canonical result
        summary.json        how the repeats compare; informational, not a versioned document

A subject's Dockerfile may copy from the build context ``shared``: the files every subject of its
runtime shares, ``subjects/_shared/<runtime>/`` (a driver helper, for example). Only a subject
whose Dockerfile names that context gets it, and its files count towards the image's content tag.
Every image also gets the build context ``setup``: exactly the layer's declared bootstrap file,
or nothing (ADR-0029); the Dockerfile copies it next to the driver. The image has no entrypoint
of its own: the runner starts it with the layer's declared start command.
The pinned runtime image reaches the Dockerfile as the runtime's build argument (``PYTHON_IMAGE``,
``NODE_IMAGE``, ``JAVA_IMAGE``; ADR-0026), and any further pinned image the runtime builds with as
its own (``GRADLE_IMAGE`` for Java; ADR-0032).

The image builder and the runner are parameters, so tests replace them.
"""

import hashlib
import json
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from canitrace.catalogue import DOCKERFILE, RUNTIMES, Layer, Subject
from canitrace.documents import canonical_json, digest
from canitrace.rubric import checks_for, known_checks, load_scenario, scenario_versions
from canitrace.runner import evidence
from canitrace.runner.execute import (
    BUILD_SECONDS,
    COMMAND_SECONDS,
    IMAGE_LOCKS,
    Docker,
    Outcome,
    Result,
    subprocess_docker,
)
from canitrace.runner.plan import JOURNAL_FILE, OTLP_FILES, RunSpec, pinned_images
from canitrace.scoring import Repeat, score

Doc = dict[str, Any]
RESULT_FILE = "result.json"
SUMMARY_FILE = "summary.json"
DEFAULT_REPEATS = 3
DEFAULT_TIMEOUT = 120
SHARED_DIR = "_shared"
SHARED_CONTEXT = "shared"
SETUP_CONTEXT = "setup"
_INDEX = re.compile(r"\[[0-9]+\]")

type BuildImage = Callable[[Subject, Layer], str]
type RunOnce = Callable[[RunSpec, Path], Outcome]


class MeasureError(RuntimeError):
    """A measurement could not produce a trustworthy result. Its evidence stays on disk."""


# --- the subject image --------------------------------------------------------------------


def _files(directory: Path) -> Iterator[Path]:
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if path.is_file() and not any(
            part.startswith(".") or part == "__pycache__" for part in relative.parts
        ):
            yield path


def shared_context(subject: Subject) -> Path | None:
    """The shared files of the subject's runtime, if its Dockerfile copies from them."""
    dockerfile = (subject.directory / DOCKERFILE).read_text("utf-8")
    if f"--from={SHARED_CONTEXT} " not in dockerfile:
        return None
    directory = subject.directory.parent / SHARED_DIR / subject.runtime_name
    if not directory.is_dir():
        raise MeasureError(f"{subject.id} copies from {directory}, which does not exist")
    return directory


def image_inputs_sha256(subject: Subject, layer: Layer) -> str:
    """Digest of everything a subject image is built from: the base image, the layer, files."""
    hasher = hashlib.sha256()
    hasher.update(pinned_images()[subject.runtime_image].reference.encode() + b"\0")
    for _, reference in _build_images(subject):
        hasher.update(reference.encode() + b"\0")
    hasher.update(layer.id.encode() + b"\0")
    for path in _files(subject.directory):
        name = path.relative_to(subject.directory).as_posix().encode()
        hasher.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    shared = shared_context(subject)
    if shared is not None:
        for path in _files(shared):
            name = f"{SHARED_CONTEXT}/{path.relative_to(shared).as_posix()}".encode()
            hasher.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    if layer.bootstrap is not None:
        name = f"{SETUP_CONTEXT}/{layer.bootstrap.name}".encode()
        hasher.update(name + b"\0" + hashlib.sha256(layer.bootstrap.read_bytes()).digest())
    return hasher.hexdigest()


def _build_images(subject: Subject) -> list[tuple[str, str]]:
    """Build argument and pinned reference of each further image the runtime builds with."""
    images = RUNTIMES[subject.runtime_name].build_images
    return [(arg, pinned_images()[key].reference) for arg, key in sorted(images.items())]


def subject_image_tag(subject: Subject, layer: Layer) -> str:
    """A tag that changes whenever anything the image is built from changes."""
    return f"canitrace-subject-{subject.id}:{layer.id}-{image_inputs_sha256(subject, layer)[:16]}"


def ensure_subject_image(subject: Subject, layer: Layer, docker: Docker = subprocess_docker) -> str:
    """Build the layer's image unless an image with its content tag exists. Returns the tag."""
    tag = subject_image_tag(subject, layer)
    # Measurements running at once build one tag one at a time; the others then find it.
    with IMAGE_LOCKS.hold(tag):
        return _ensure(subject, layer, tag, docker)


def _ensure(subject: Subject, layer: Layer, tag: str, docker: Docker) -> str:
    if docker(["docker", "image", "inspect", tag], timeout=COMMAND_SECONDS).code == 0:
        return tag
    shared = shared_context(subject)
    contexts = [] if shared is None else [f"--build-context={SHARED_CONTEXT}={shared}"]
    with tempfile.TemporaryDirectory(prefix="canitrace-setup-") as setup:
        if layer.bootstrap is not None:
            shutil.copyfile(layer.bootstrap, Path(setup) / layer.bootstrap.name)
        contexts.append(f"--build-context={SETUP_CONTEXT}={setup}")
        built = _build(subject, layer, tag, contexts, docker)
    if built.code != 0:
        message = built.stderr.decode("utf-8", "replace").strip()[-2000:]
        raise MeasureError(f"building {tag} failed ({built.code}): {message}")
    return tag


def _build(subject: Subject, layer: Layer, tag: str, contexts: list[str], docker: Docker) -> Result:
    return docker(
        [
            "docker",
            "build",
            "--quiet",
            "--load",
            "--label=canitrace.role=subject-image",
            f"--label=canitrace.subject={subject.id}",
            f"--label=canitrace.layer={layer.id}",
            f"--label=canitrace.inputs_sha256={image_inputs_sha256(subject, layer)}",
            f"--build-arg={RUNTIMES[subject.runtime_name].build_arg}="
            f"{pinned_images()[subject.runtime_image].reference}",
            *(f"--build-arg={arg}={reference}" for arg, reference in _build_images(subject)),
            f"--build-arg=LAYER={layer.id}",
            f"--tag={tag}",
            *contexts,
            str(subject.directory),
        ],
        timeout=BUILD_SECONDS,
    )


# --- checking the repeats -----------------------------------------------------------------


def _artifacts(outcome: Outcome) -> dict[str, Doc]:
    return {a["path"]: a for a in cast(list[Doc], outcome.index["artifacts"])}


def read_artifact(outcome: Outcome, path: str) -> bytes:
    """A file of a run, refused if it no longer matches its evidence index."""
    data = (outcome.run_dir / path).read_bytes()
    expected = _artifacts(outcome)[path]["sha256"]
    if hashlib.sha256(data).hexdigest() != expected:
        raise MeasureError(f"{outcome.run_dir / path} does not match its evidence index")
    return data


def _went_as_scripted(outcome: Outcome, calls: int) -> list[str]:
    """Problems with a run that make its evidence unfit to score."""
    where = outcome.run_dir.name
    exit_status = outcome.index["exit"]
    if exit_status["timed_out"]:
        return [f"run {where}: the subject timed out"]
    if exit_status["code"] != 0:
        tail = (outcome.run_dir / evidence.STDERR_FILE).read_bytes()[-500:]
        return [
            f"run {where}: the subject exited {exit_status['code']}: "
            + tail.decode("utf-8", "replace").strip()
        ]
    journal = [json.loads(line) for line in read_artifact(outcome, JOURNAL_FILE).splitlines()]
    problems = [
        f"run {where}: mock request {entry['seq']} was not scripted: {entry['violation']}"
        for entry in journal
        if not entry["expected"] or entry["violation"] is not None
    ]
    if len(journal) != calls:
        problems.append(f"run {where}: {len(journal)} requests to the mock, expected {calls}")
    return problems


def _flatten(value: object, path: str, into: dict[str, object]) -> None:
    """Leaf values by path. OTLP key-value lists are keyed by their key, other lists by index."""
    if isinstance(value, dict):
        for key, item in cast(dict[str, object], value).items():
            _flatten(item, f"{path}.{key}" if path else key, into)
    elif isinstance(value, list):
        for position, item in enumerate(cast(list[object], value)):
            pair = cast(dict[str, object], item) if isinstance(item, dict) else {}
            if "key" in pair and "value" in pair:
                _flatten(pair["value"], f"{path}[{pair['key']}]", into)
            else:
                _flatten(cast(object, item), f"{path}[{position}]", into)
    else:
        into[path] = value


def _general(path: str) -> str:
    """``spans[3].traceId`` becomes ``spans[].traceId``; attribute keys are kept."""
    return _INDEX.sub("[]", path)


def varying_fields(exports: Sequence[bytes]) -> list[str]:
    """Fields of OTLP/JSON exports whose values differ between repeats, or that only some have.

    Paths are generalised (``resourceSpans[].scopeSpans[].spans[].traceId``) and sorted. The
    evidence itself is never normalised; this only reports what varies.
    """
    flats: list[dict[str, object]] = []
    for export in exports:
        flat: dict[str, object] = {}
        for number, line in enumerate(export.splitlines()):
            if line.strip():
                _flatten(json.loads(line), f"[{number}]", flat)
        flats.append(flat)
    varying: set[str] = set()
    for flat in flats[1:]:
        for path in flats[0].keys() | flat.keys():
            if flats[0].get(path, varying) != flat.get(path, varying):
                varying.add(_general(path).removeprefix("[]."))
    return sorted(varying)


# --- measuring ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Measurement:
    directory: Path
    result: Doc
    summary: Doc
    outcomes: tuple[Outcome, ...]


def measurement_dir(out: Path, subject: Subject, layer_id: str, scenario_id: str) -> Path:
    version = scenario_versions()[scenario_id]
    return out / subject.id / layer_id / f"{scenario_id}.v{version}"


def _spec(
    subject: Subject, layer: Layer, scenario_id: str, image: str, index: int, of: int, timeout: int
) -> RunSpec:
    return RunSpec(
        run_id=str(uuid.uuid4()),
        image=image,
        subject_id=subject.id,
        subject_language=subject.language,
        subject_package=subject.package,
        runtime_name=subject.runtime_name,
        runtime_version=pinned_images()[subject.runtime_image].tag.split("-", 1)[0],
        scenario_id=scenario_id,
        scenario_version=scenario_versions()[scenario_id],
        layer_id=layer.id,
        layer_packages=layer.packages,
        layer_config=layer.config,
        lock_path=layer.lock,
        lock_format=subject.lock_format,
        repeat_index=index,
        repeat_of=of,
        timeout_seconds=timeout,
        scenario_api=subject.api,
        layer_start=layer.start,
        layer_files=layer.files,
    )


def _write(path: Path, document: object) -> None:
    with path.open("xb") as f:
        f.write(canonical_json(document))


def measure(
    subject: Subject,
    layer_id: str,
    scenario_id: str,
    *,
    out: Path,
    rubric: Doc,
    scorer_version: str,
    scorer_commit: str,
    run: RunOnce,
    build: BuildImage = ensure_subject_image,
    repeats: int = DEFAULT_REPEATS,
    timeout_seconds: int = DEFAULT_TIMEOUT,
) -> Measurement:
    """Build, run ``repeats`` times, check, score and write the result. Raises MeasureError."""
    layer = subject.layer(layer_id)
    if scenario_id in subject.skipped:
        reason = subject.skipped[scenario_id]
        raise MeasureError(f"{subject.id} skips scenario {scenario_id}: {reason}")
    if scenario_id not in subject.scenarios:
        raise MeasureError(f"{subject.id} does not drive scenario {scenario_id}")
    if repeats < 1:
        raise MeasureError("repeats must be at least 1")
    checks = [c["id"] for c in checks_for(rubric, scenario_id)]
    # A declaration may name a check of another rubric version; each rubric applies its own.
    unknown = sorted(set(subject.not_applicable) - known_checks())
    if unknown:
        raise MeasureError(f"{subject.id} declares unknown checks not applicable: {unknown}")
    scenario = load_scenario(scenario_id, scenario_versions()[scenario_id], subject.api)

    directory = measurement_dir(out, subject, layer_id, scenario_id).resolve()
    if directory.exists():
        raise MeasureError(f"{directory} already exists")
    # Layer OBI runs L0's image with OBI next to it (ADR-0021); the runner adds the sidecar.
    image = build(subject, subject.layer(layer.image_layer))
    directory.mkdir(parents=True)

    outcomes: list[Outcome] = []
    for index in range(repeats):
        spec = _spec(subject, layer, scenario_id, image, index, repeats, timeout_seconds)
        outcomes.append(run(spec, directory))

    problems = [p for o in outcomes for p in _went_as_scripted(o, scenario["truth"]["calls"])]
    journals = [_artifacts(o)[JOURNAL_FILE]["sha256"] for o in outcomes]
    if not problems and len(set(journals)) != 1:
        problems.append(f"the mock journal differs between repeats: {journals}")
    if problems:
        raise MeasureError("; ".join(problems))

    exports = {
        signal: [read_artifact(o, name) for o in outcomes] for signal, name in OTLP_FILES.items()
    }
    result = score(
        [
            Repeat.from_otlp(o.manifest, o.index, traces, metrics, read_artifact(o, JOURNAL_FILE))
            for o, traces, metrics in zip(
                outcomes, exports["traces"], exports["metrics"], strict=True
            )
        ],
        rubric=rubric,
        scorer_version=scorer_version,
        scorer_commit=scorer_commit,
        not_applicable=subject.not_applicable_for(checks),
        agent_entrypoint=subject.agent_entrypoint,
    )
    summary = _summary(outcomes, result, journals[0], exports)
    _write(directory / RESULT_FILE, result)
    _write(directory / SUMMARY_FILE, summary)
    return Measurement(directory, result, summary, tuple(outcomes))


def _summary(
    outcomes: Sequence[Outcome], result: Doc, journal: str, exports: Mapping[str, list[bytes]]
) -> Doc:
    flaky = sorted(
        c["id"]
        for c in result["checks"]
        for axis in ("capability", "conformance")
        if c[axis] and c[axis]["outcome"] == "flaky"
    )
    return {
        "result_sha256": digest(result),
        "runs": [o.manifest["run_id"] for o in outcomes],
        "image_digest": outcomes[0].manifest["environment"]["image_digest"],
        "lock_sha256": outcomes[0].manifest["lock"]["sha256"],
        "mock_journal_sha256": journal,
        "otlp_sha256": {
            signal: [hashlib.sha256(e).hexdigest() for e in data]
            for signal, data in sorted(exports.items())
        },
        "otlp_varying": {signal: varying_fields(data) for signal, data in sorted(exports.items())},
        "flaky_checks": sorted(set(flaky)),
        "outcomes": {
            c["id"]: [
                c["capability"]["outcome"],
                c["conformance"]["outcome"] if c["conformance"] else None,
            ]
            for c in result["checks"]
        },
    }
