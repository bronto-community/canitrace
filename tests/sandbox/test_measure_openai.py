"""openai-python measured for real: image, sandbox, repeats, scoring (ADR-0013).

Every layer and scenario is measured with two repeats. The outcomes are compared with a small
golden table (check to capability and conformance outcome), never with evidence digests, so the
golden changes only when what the subject emits, or how it is scored, changes.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
import os
import re
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import canitrace
from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from canitrace.measure import Measurement, measure
from canitrace.rubric import load_rubric
from canitrace.runner.execute import harness_info, run

pytestmark = pytest.mark.docker

GOLDEN = Path(__file__).parent.parent / "fixtures" / "golden" / "measure" / "openai-python.json"
REPEATS = 2
CASES = [
    (layer, scenario)
    for layer in ("L0", "L1", "L3")
    for scenario in ("chat.basic", "chat.cached", "chat.error")
]
VOLATILE = re.compile(
    r"([tT]imeUnixNano|\.traceId|\.spanId|\[service\.instance\.id\]\.stringValue"
    r"|dataPoints\[\]\.(sum|min|max|bucketCounts\[\])|dataPoints\[\]\.exemplars\[\]\..+)$"
)
"""Fields that may differ between repeats: times, ids, the SDK's random instance id, and the
values of duration histograms. Anything else that varies is nondeterminism to look into."""


def format_golden(table: dict[str, dict[str, Any]]) -> str:
    """One line per check, so a changed outcome is a one-line diff."""
    layers: list[str] = []
    for layer, scenarios in sorted(table.items()):
        blocks: list[str] = []
        for scenario, checks in sorted(scenarios.items()):
            rows = ",\n".join(f'      "{c}": {json.dumps(o)}' for c, o in sorted(checks.items()))
            blocks.append(f'    "{scenario}": {{\n{rows}\n    }}')
        layers.append(f'  "{layer}": {{\n' + ",\n".join(blocks) + "\n  }")
    return "{\n" + ",\n".join(layers) + "\n}\n"


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> dict[tuple[str, str], Measurement]:
    subject = load_subject("openai-python")
    harness = harness_info()
    out = tmp_path_factory.mktemp("measurements")
    return {
        (layer, scenario): measure(
            subject,
            layer,
            scenario,
            out=out,
            rubric=load_rubric("1"),
            scorer_version=canitrace.__version__,
            scorer_commit=harness.commit,
            run=partial(run, harness=harness),
            repeats=REPEATS,
        )
        for layer, scenario in CASES
    }


@pytest.fixture(scope="module")
def golden(measurements: dict[tuple[str, str], Measurement]) -> dict[str, Any]:
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        table: dict[str, dict[str, Any]] = {}
        for (layer, scenario), measurement in measurements.items():
            table.setdefault(layer, {})[scenario] = measurement.summary["outcomes"]
        GOLDEN.write_text(format_golden(table), "utf-8")
    text = GOLDEN.read_text("utf-8")
    assert text == format_golden(json.loads(text)), "the golden is not in its canonical layout"
    return json.loads(text)


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_result_is_valid_and_canonical(
    measurements: dict[tuple[str, str], Measurement], layer: str, scenario: str
) -> None:
    measurement = measurements[layer, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: dict[tuple[str, str], Measurement],
    golden: dict[str, Any],
    layer: str,
    scenario: str,
) -> None:
    assert measurements[layer, scenario].summary["outcomes"] == golden[layer][scenario]


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_repeats_agree(
    measurements: dict[tuple[str, str], Measurement], layer: str, scenario: str
) -> None:
    summary = measurements[layer, scenario].summary
    assert summary["flaky_checks"] == []
    # measure() already refused a mock journal that differs between repeats.
    for signal, fields in summary["otlp_varying"].items():
        unexpected = [f for f in fields if not VOLATILE.search(f)]
        assert not unexpected, f"{signal} varies beyond times and ids: {unexpected}"


def test_native_layers_emit_nothing(measurements: dict[tuple[str, str], Measurement]) -> None:
    """The SDK has no OpenTelemetry support: L0, and L1 with its debug logging, export nothing."""
    for (layer, _), measurement in measurements.items():
        if layer in ("L0", "L1"):
            for outcome in measurement.outcomes:
                sizes = {a["kind"]: a["size_bytes"] for a in outcome.index["artifacts"]}
                assert sizes["otlp-traces"] == sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


def test_l1_turns_on_the_sdk_debug_log(measurements: dict[tuple[str, str], Measurement]) -> None:
    """L1's setting takes effect: the SDK logs its requests to stderr, and nothing else."""
    for (layer, _), measurement in measurements.items():
        for outcome in measurement.outcomes:
            logged = b"openai._base_client" in outcome.execution.stderr
            assert logged == (layer == "L1")


def test_runs_record_the_image_and_lock(measurements: dict[tuple[str, str], Measurement]) -> None:
    subject = load_subject("openai-python")
    for (layer, _), measurement in measurements.items():
        lock = subject.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
