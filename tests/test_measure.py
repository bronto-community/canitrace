"""Orchestration of a measurement, with a fake image builder and a fake runner (ADR-0013)."""

import hashlib
import json
import shutil
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import Layer, Subject, load_subject
from canitrace.documents import canonical_json, digest, validate
from canitrace.measure import (
    SHARED_DIR,
    MeasureError,
    Measurement,
    ensure_subject_image,
    measure,
    shared_context,
    subject_image_tag,
    varying_fields,
)
from canitrace.measure import __main__ as cli
from canitrace.mock.openai_chat import script_sha256
from canitrace.rubric import load_rubric, load_scenario
from canitrace.runner import evidence
from canitrace.runner.execute import Execution, Outcome, Result
from canitrace.runner.plan import RunSpec
from tests import otlp_build as b
from tests.runner_helpers import IMAGE_ID, FakeDocker
from tests.test_scoring import conformant_metrics, conformant_span

Doc = dict[str, Any]
COMMIT = "c2f7d16a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
HARNESS = evidence.Harness("0.0.0", COMMIT, False)
RUBRIC = load_rubric("1")
SUBJECT = load_subject("openai-python")
JOURNAL_LINE = b'{"expected":true,"seq":1,"violation":null}\n'

type Bytes = bytes | Callable[[int], bytes]


def _at(value: Bytes, index: int) -> bytes:
    return value(index) if callable(value) else value


class FakeRun:
    """Writes a run directory the way the runner does, with the given telemetry per repeat."""

    def __init__(
        self,
        traces: Bytes = b"",
        metrics: Bytes = b"",
        *,
        journal: Bytes = JOURNAL_LINE,
        exit_code: int = 0,
        timed_out: bool = False,
        tamper: bool = False,
    ) -> None:
        self.traces, self.metrics, self.journal = traces, metrics, journal
        self.exit_code, self.timed_out, self.tamper = exit_code, timed_out, tamper
        self.specs: list[RunSpec] = []

    def __call__(self, spec: RunSpec, out_dir: Path) -> Outcome:
        index = len(self.specs)
        self.specs.append(spec)
        run_dir = out_dir / spec.run_id
        run_dir.mkdir()
        lock = spec.lock_path.read_bytes()
        scenario = load_scenario(spec.scenario_id, spec.scenario_version)
        manifest = evidence.build_manifest(
            spec,
            created_at="2026-12-07T09:00:00Z",
            harness=HARNESS,
            image=evidence.SubjectImage(IMAGE_ID, "linux", "amd64"),
            mock_version="0.0.0",
            script_sha256=script_sha256(scenario),
            lock_sha256=hashlib.sha256(lock).hexdigest(),
        )
        evidence.write_document(run_dir / evidence.MANIFEST_FILE, manifest)
        files = {
            "otlp-traces.jsonl": _at(self.traces, index),
            "otlp-metrics.jsonl": _at(self.metrics, index),
            "otlp-logs.jsonl": b"",
            "mock-journal.jsonl": _at(self.journal, index),
            evidence.STDOUT_FILE: b"{}\n",
            evidence.STDERR_FILE: b"",
            evidence.DIFF_FILE: b"",
            f"lock/{spec.lock_path.name}": lock,
        }
        for name, data in files.items():
            (run_dir / name).parent.mkdir(exist_ok=True)
            (run_dir / name).write_bytes(data)
        index_doc = evidence.build_index(
            run_dir,
            evidence.run_entries(spec.lock_path.name),
            manifest=manifest,
            started_at="2026-12-07T09:00:01Z",
            finished_at="2026-12-07T09:00:02Z",
            exit_code=self.exit_code,
            timed_out=self.timed_out,
        )
        evidence.write_document(run_dir / evidence.INDEX_FILE, index_doc)
        if self.tamper:
            (run_dir / "otlp-traces.jsonl").write_bytes(b"changed after indexing\n")
        execution = Execution(self.exit_code, self.timed_out, b"{}\n", b"", b"")
        return Outcome(run_dir, manifest, index_doc, execution)


def built(subject: Subject, layer: Layer) -> str:
    return f"subject:{layer.id}"


def go(
    tmp_path: Path,
    runner: FakeRun,
    *,
    subject: Subject = SUBJECT,
    layer: str = "L3",
    scenario: str = "chat.basic",
    repeats: int = 3,
) -> Measurement:
    return measure(
        subject,
        layer,
        scenario,
        out=tmp_path / "out",
        rubric=RUBRIC,
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
        run=runner,
        build=built,
        repeats=repeats,
    )


def conformant(scenario: str = "basic") -> FakeRun:
    tokens = {"basic": (23, 7), "cached": (1310, 9), "error": (0, 0)}[scenario]
    return FakeRun(b.traces(conformant_span(scenario)), conformant_metrics(*tokens))


def outcomes(result: Doc) -> dict[str, tuple[str, str | None]]:
    return {
        c["id"]: (c["capability"]["outcome"], c["conformance"] and c["conformance"]["outcome"])
        for c in result["checks"]
    }


# --- a measurement ------------------------------------------------------------------------


def test_measurement_writes_a_valid_canonical_result(tmp_path: Path) -> None:
    measurement = go(tmp_path, conformant())
    directory = tmp_path / "out" / "openai-python" / "L3" / "chat.basic.v1"
    assert measurement.directory == directory.resolve()
    written = (directory / "result.json").read_bytes()
    assert written == canonical_json(measurement.result)
    assert validate(json.loads(written)) == "result"
    assert measurement.result["inputs"]["evidence"] == [
        digest(o.index) for o in measurement.outcomes
    ]
    assert measurement.result["inputs"]["scorer"] == {"version": "0.0.0", "commit": COMMIT}
    assert all(
        outcome == ("pass", "pass") or outcome == ("pass", None)
        for outcome in outcomes(measurement.result).values()
    )


def test_runs_are_repeats_of_one_spec(tmp_path: Path) -> None:
    runner = conformant()
    go(tmp_path, runner)
    layer = SUBJECT.layers["L3"]
    assert [(s.repeat_index, s.repeat_of) for s in runner.specs] == [(0, 3), (1, 3), (2, 3)]
    assert len({s.run_id for s in runner.specs}) == 3
    for spec in runner.specs:
        assert spec.image == "subject:L3"
        assert spec.subject_package == SUBJECT.package
        assert spec.layer_packages == layer.packages
        assert dict(spec.layer_config) == dict(layer.config)
        assert spec.lock_path == layer.lock
        assert spec.runtime_version == "3.14.10"


def test_summary_reports_how_repeats_compare(tmp_path: Path) -> None:
    def traces(index: int) -> bytes:
        span = conformant_span() | {"traceId": f"{index:032x}", "startTimeUnixNano": str(index)}
        return b.traces(span)

    measurement = go(tmp_path, FakeRun(traces, conformant_metrics()))
    summary = json.loads((measurement.directory / "summary.json").read_bytes())
    assert summary == measurement.summary
    assert summary["flaky_checks"] == []
    assert summary["mock_journal_sha256"] == hashlib.sha256(JOURNAL_LINE).hexdigest()
    assert summary["otlp_varying"] == {
        "logs": [],
        "metrics": [],
        "traces": [
            "resourceSpans[].scopeSpans[].spans[].startTimeUnixNano",
            "resourceSpans[].scopeSpans[].spans[].traceId",
        ],
    }
    assert summary["outcomes"]["span.single"] == ["pass", None]
    assert summary["result_sha256"] == digest(measurement.result)


def test_disagreeing_repeats_are_flaky_not_refused(tmp_path: Path) -> None:
    def traces(index: int) -> bytes:
        return b.traces(conformant_span(drop="gen_ai.response.id" if index == 1 else ""))

    measurement = go(tmp_path, FakeRun(traces, conformant_metrics()))
    assert measurement.summary["flaky_checks"] == ["call.response_id"]
    check = {c["id"]: c for c in measurement.result["checks"]}["call.response_id"]
    assert check["capability"] == {"outcome": "flaky", "per_repeat": ["pass", "missing", "pass"]}


def test_nothing_emitted_is_missing(tmp_path: Path) -> None:
    measurement = go(tmp_path, FakeRun(), layer="L0", scenario="chat.error", repeats=2)
    assert set(outcomes(measurement.result).values()) <= {("missing", "missing"), ("missing", None)}


def test_declared_not_applicable_reaches_the_scorer(tmp_path: Path) -> None:
    subject = replace(SUBJECT, not_applicable={"usage.cache_read_input_tokens": "reviewed"})
    measurement = go(tmp_path, conformant("cached"), subject=subject, scenario="chat.cached")
    found = outcomes(measurement.result)["usage.cache_read_input_tokens"]
    assert found == ("not_applicable", "not_applicable")
    # Checks of other scenarios are not this scenario's business.
    go(tmp_path / "basic", conformant(), subject=subject)


def test_a_check_of_another_rubric_may_be_declared(tmp_path: Path) -> None:
    # A subject declares rubric v2's checks before rubric v2 scores it; rubric 1 ignores them.
    subject = replace(SUBJECT, not_applicable={"agent.name": "the SDK has no agent"})
    found = outcomes(go(tmp_path, conformant(), subject=subject).result)
    assert "agent.name" not in found


def test_rubric_2_reads_the_journal(tmp_path: Path) -> None:
    """dup.propagation counts traceparent headers in the mock journal (ADR-0031)."""
    counts = b',"request":{"propagation_headers":{"baggage":0,"traceparent":2,"tracestate":0}}'
    runner = conformant()
    runner.journal = JOURNAL_LINE.replace(b',"seq"', counts + b',"seq"')
    result = measure(
        SUBJECT,
        "L3",
        "chat.basic",
        out=tmp_path / "out",
        rubric=load_rubric("2"),
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
        run=runner,
        build=built,
        repeats=1,
    ).result
    assert result["inputs"]["rubric"] == "2"
    assert outcomes(result)["dup.propagation"] == ("fail", None)
    assert outcomes(result)["dup.http_span"] == ("pass", None)


# --- refusals -----------------------------------------------------------------------------


def _refused(tmp_path: Path, runner: FakeRun, problem: str, **kwargs: Any) -> None:
    with pytest.raises(MeasureError, match=problem):
        go(tmp_path, runner, **kwargs)
    directory = tmp_path / "out" / "openai-python" / kwargs.get("layer", "L3") / "chat.basic.v1"
    assert not (directory / "result.json").exists()


def test_a_failed_subject_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, FakeRun(exit_code=1), "exited 1")


def test_a_timed_out_subject_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, FakeRun(exit_code=137, timed_out=True), "timed out")


def test_an_unscripted_request_is_refused(tmp_path: Path) -> None:
    journal = b'{"expected":false,"seq":1,"violation":"unknown_route"}\n'
    _refused(tmp_path, FakeRun(journal=journal), "not scripted: unknown_route")


def test_a_wrong_number_of_calls_is_refused(tmp_path: Path) -> None:
    second = JOURNAL_LINE.replace(b'"seq":1', b'"seq":2')
    _refused(tmp_path, FakeRun(journal=JOURNAL_LINE + second), "2 requests to the mock, expected 1")


def test_a_journal_that_differs_between_repeats_is_refused(tmp_path: Path) -> None:
    def journal(index: int) -> bytes:
        return JOURNAL_LINE.replace(b"}", b',"x":%d}' % index)

    _refused(tmp_path, FakeRun(journal=journal), "mock journal differs between repeats")


def test_evidence_changed_after_indexing_is_refused(tmp_path: Path) -> None:
    _refused(tmp_path, FakeRun(tamper=True), "does not match its evidence index")


def test_an_existing_measurement_is_not_overwritten(tmp_path: Path) -> None:
    go(tmp_path, conformant())
    with pytest.raises(MeasureError, match="already exists"):
        go(tmp_path, conformant())


def test_obi_runs_the_l0_image(tmp_path: Path) -> None:
    """Layer OBI is L0's image with the sidecar the runner adds (ADR-0021)."""
    layers: list[str] = []

    def build(subject: Subject, layer: Layer) -> str:
        layers.append(layer.id)
        return f"subject:{layer.id}"

    runner = conformant()
    measure(
        SUBJECT,
        "OBI",
        "chat.basic",
        out=tmp_path / "out",
        rubric=RUBRIC,
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
        run=runner,
        build=build,
        repeats=1,
    )
    assert layers == ["L0"]
    spec = runner.specs[0]
    assert (spec.layer_id, spec.image) == ("OBI", "subject:L0")
    assert spec.lock_path == SUBJECT.layers["L0"].lock
    assert spec.layer_packages == SUBJECT.layers["OBI"].packages
    assert (tmp_path / "out" / "openai-python" / "OBI" / "chat.basic.v1" / "result.json").is_file()


def test_unknown_layer_scenario_and_checks_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="has no layer L2"):
        go(tmp_path, conformant(), layer="L2")
    with pytest.raises(MeasureError, match="does not drive scenario"):
        go(tmp_path, conformant(), subject=replace(SUBJECT, scenarios=("chat.error",)))
    skipping = replace(SUBJECT, skipped={"chat.basic": "the SDK does not run tools"})
    with pytest.raises(MeasureError, match=r"skips scenario chat\.basic: the SDK does not run"):
        go(tmp_path, conformant(), subject=skipping)
    with pytest.raises(MeasureError, match="unknown checks"):
        go(tmp_path, conformant(), subject=replace(SUBJECT, not_applicable={"no.such": "x"}))
    with pytest.raises(MeasureError, match="at least 1"):
        go(tmp_path, conformant(), repeats=0)


# --- what varies --------------------------------------------------------------------------


def test_varying_fields_keys_attributes_by_name() -> None:
    first = b.traces(b.span("chat x", {"a": 1, "b": "same"}))
    second = b.traces(b.span("chat x", {"b": "same", "a": 2}))
    assert varying_fields([first, second]) == [
        "resourceSpans[].scopeSpans[].spans[].attributes[a].intValue"
    ]


def test_varying_fields_reports_what_only_some_repeats_have() -> None:
    first = b.traces(b.span("chat x", {"a": 1}))
    second = b.traces(b.span("chat x", {"a": 1, "extra": True}))
    assert varying_fields([first, second]) == [
        "resourceSpans[].scopeSpans[].spans[].attributes[extra].boolValue"
    ]
    assert varying_fields([first, first, first]) == []
    assert varying_fields([b"", b""]) == []


# --- the subject image --------------------------------------------------------------------


def _copy_with_shared(tmp_path: Path, subject_id: str) -> Subject:
    catalogue = SUBJECT.directory.parent
    shutil.copytree(
        catalogue / subject_id,
        tmp_path / subject_id,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    if not (tmp_path / SHARED_DIR).exists():
        shutil.copytree(
            catalogue / SHARED_DIR,
            tmp_path / SHARED_DIR,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    return load_subject(subject_id, tmp_path)


def test_image_tag_follows_the_content(tmp_path: Path) -> None:
    subject = _copy_with_shared(tmp_path, "openai-python")
    l0, l3 = subject.layers["L0"], subject.layers["L3"]
    tag = subject_image_tag(subject, l3)
    assert tag.startswith("canitrace-subject-openai-python:L3-")
    assert subject_image_tag(subject, l0) != tag
    (subject.directory / "__pycache__").mkdir()
    (subject.directory / "__pycache__" / "driver.pyc").write_bytes(b"ignored")
    assert subject_image_tag(subject, l3) == tag
    (subject.directory / "driver.py").write_text("changed\n", "utf-8")
    assert subject_image_tag(subject, l3) != tag


def test_the_bootstrap_counts_towards_the_tag(tmp_path: Path) -> None:
    subject = _copy_with_shared(tmp_path, "anthropic-node")
    tag = subject_image_tag(subject, subject.layers["L3"])
    (subject.directory / "L3" / "telemetry.mjs").write_text("changed\n", "utf-8")
    subject = load_subject("anthropic-node", tmp_path)
    assert subject_image_tag(subject, subject.layers["L3"]) != tag


def test_shared_files_count_only_for_subjects_that_copy_them(tmp_path: Path) -> None:
    framework = _copy_with_shared(tmp_path, "langchain-python")
    sdk = _copy_with_shared(tmp_path, "openai-python")
    dockerfile = sdk.directory / "Dockerfile"
    dockerfile.write_text(
        "".join(
            line
            for line in dockerfile.read_text("utf-8").splitlines(keepends=True)
            if "--from=shared" not in line
        ),
        "utf-8",
    )
    shared = tmp_path / SHARED_DIR / "python"
    assert shared_context(framework) == shared
    assert shared_context(sdk) is None
    tags = (
        subject_image_tag(framework, framework.layers["L3"]),
        subject_image_tag(sdk, sdk.layers["L3"]),
    )
    (shared / "canitrace_driver.py").write_text("changed\n", "utf-8")
    assert subject_image_tag(framework, framework.layers["L3"]) != tags[0]
    assert subject_image_tag(sdk, sdk.layers["L3"]) == tags[1]


def test_a_missing_shared_directory_is_refused(tmp_path: Path) -> None:
    framework = _copy_with_shared(tmp_path, "pydantic-ai-python")
    shutil.rmtree(tmp_path / SHARED_DIR)
    with pytest.raises(MeasureError, match="does not exist"):
        subject_image_tag(framework, framework.layers["L1"])


def test_shared_files_are_a_named_build_context() -> None:
    def missing(argv: Sequence[str]) -> Result:
        return Result(1, b"", b"No such image")

    framework = load_subject("pydantic-ai-python")
    docker = FakeDocker({("docker", "image", "inspect"): missing})
    ensure_subject_image(framework, framework.layers["L2"], docker)
    build = docker.calls[-1]
    shared = framework.directory.parent / SHARED_DIR / "python"
    assert f"--build-context=shared={shared}" in build
    assert build[-1] == str(framework.directory)


@pytest.mark.parametrize(
    ("subject_id", "layer_id", "files"),
    [
        ("openai-python", "L0", ["telemetry.py"]),
        ("openai-python", "L3", []),
        ("pydantic-ai-python", "L2", ["telemetry.py"]),
        ("anthropic-node", "L3", ["telemetry.mjs"]),
        ("anthropic-node", "L3-auto", []),
    ],
)
def test_the_setup_context_is_the_declared_bootstrap(
    subject_id: str, layer_id: str, files: list[str]
) -> None:
    """The image gets the layer's bootstrap file, byte for byte, and nothing else (ADR-0029)."""
    subject = load_subject(subject_id)
    layer = subject.layers[layer_id]
    seen: dict[str, bytes] = {}

    def missing(argv: Sequence[str]) -> Result:
        return Result(1, b"", b"No such image")

    def build(argv: Sequence[str]) -> Result:
        setup = next(a for a in argv if a.startswith("--build-context=setup="))
        directory = Path(setup.removeprefix("--build-context=setup="))
        seen.update({p.name: p.read_bytes() for p in directory.iterdir()})
        return Result(0, b"", b"")

    docker = FakeDocker({("docker", "image", "inspect"): missing, ("docker", "build"): build})
    ensure_subject_image(subject, layer, docker)
    assert sorted(seen) == files
    if layer.bootstrap is not None:
        assert seen[layer.bootstrap.name] == layer.bootstrap.read_bytes()


def test_an_existing_image_is_not_rebuilt() -> None:
    docker = FakeDocker()
    tag = ensure_subject_image(SUBJECT, SUBJECT.layers["L3"], docker)
    assert tag == subject_image_tag(SUBJECT, SUBJECT.layers["L3"])
    assert docker.commands() == ["image"]


def test_a_missing_image_is_built_with_labels_and_pins() -> None:
    def missing(argv: Sequence[str]) -> Result:
        return Result(1, b"", b"No such image")

    docker = FakeDocker({("docker", "image", "inspect"): missing})
    tag = ensure_subject_image(SUBJECT, SUBJECT.layers["L3"], docker)
    build = docker.calls[-1]
    assert build[:2] == ("docker", "build")
    assert f"--tag={tag}" in build
    assert "--label=canitrace.role=subject-image" in build
    assert "--label=canitrace.layer=L3" in build
    assert "--build-arg=LAYER=L3" in build
    assert any(a.startswith("--build-arg=PYTHON_IMAGE=python:3.14.10-slim@sha256:") for a in build)
    assert build[-1] == str(SUBJECT.directory)


def test_a_node_subject_is_built_from_the_node_pin_with_its_shared_files() -> None:
    """Each runtime passes its pinned image as its own build argument, and shares the files of
    ``subjects/_shared/<runtime>/`` (ADR-0026)."""

    def missing(argv: Sequence[str]) -> Result:
        return Result(1, b"", b"No such image")

    node = load_subject("anthropic-node")
    docker = FakeDocker({("docker", "image", "inspect"): missing})
    ensure_subject_image(node, node.layers["L0"], docker)
    build = docker.calls[-1]
    assert any(a.startswith("--build-arg=NODE_IMAGE=node:26.") for a in build)
    assert not any(a.startswith("--build-arg=PYTHON_IMAGE=") for a in build)
    assert f"--build-context=shared={node.directory.parent / SHARED_DIR / 'node'}" in build

    java = load_subject("spring-ai-java")
    ensure_subject_image(java, java.layers["L0"], docker)
    build = docker.calls[-1]
    assert any(a.startswith("--build-arg=JAVA_IMAGE=eclipse-temurin:25.") for a in build)
    assert any(a.startswith("--build-arg=GRADLE_IMAGE=gradle:") for a in build)
    assert f"--build-context=shared={java.directory.parent / SHARED_DIR / 'java'}" in build


def test_a_failed_build_is_reported() -> None:
    def fails(argv: Sequence[str]) -> Result:
        return Result(1, b"", b"pip: hash mismatch")

    docker = FakeDocker({("docker", "image", "inspect"): fails, ("docker", "build"): fails})
    with pytest.raises(MeasureError, match="hash mismatch"):
        ensure_subject_image(SUBJECT, SUBJECT.layers["L3"], docker)


# --- the CLI ------------------------------------------------------------------------------

ARGS = ["--subject=openai-python", "--layer=L3", "--scenario=chat.basic", "--repeats=2"]


def test_cli_measures_and_prints_a_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def fake_measure(subject: Subject, layer: str, scenario: str, **kwargs: Any) -> Measurement:
        seen.update(subject=subject.id, layer=layer, scenario=scenario, **kwargs)
        summary: Doc = {"flaky_checks": [], "outcomes": {"span.kind": ["pass", "pass"]}}
        return Measurement(tmp_path, {}, summary, ())

    monkeypatch.setattr(cli, "measure", fake_measure)
    monkeypatch.setattr(cli, "harness_info", lambda: HARNESS)
    assert cli.main([*ARGS, f"--out={tmp_path}"]) == 0
    assert (seen["subject"], seen["layer"], seen["scenario"]) == (
        "openai-python",
        "L3",
        "chat.basic",
    )
    assert seen["repeats"] == 2
    assert seen["scorer_commit"] == COMMIT
    printed = json.loads(capsys.readouterr().out)
    assert printed == {
        "directory": str(tmp_path),
        "flaky_checks": [],
        "outcomes": {"span.kind": ["pass", "pass"]},
    }


def test_cli_reports_a_failed_measurement(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fails(*args: Any, **kwargs: Any) -> Measurement:
        raise MeasureError("the subject exited 1")

    monkeypatch.setattr(cli, "measure", fails)
    monkeypatch.setattr(cli, "harness_info", lambda: HARNESS)
    assert cli.main(ARGS) == 1
    assert "the subject exited 1" in capsys.readouterr().err


def test_cli_refuses_an_unknown_subject(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--subject=nothing", "--layer=L0", "--scenario=chat.basic"]) == 1
    assert "no subject" in capsys.readouterr().err
