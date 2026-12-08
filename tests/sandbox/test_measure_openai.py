"""openai-python measured for real: image, sandbox, repeats, scoring (ADR-0013).

Every layer and scenario is measured with two repeats. The outcomes are compared with a small
golden table (check to capability and conformance outcome), never with evidence digests, so the
golden changes only when what the subject emits, or how it is scored, changes.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
from typing import Any

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from tests.sandbox.measure_helpers import (
    SCENARIOS,
    VOLATILE,
    Measurements,
    golden_table,
    measure_cases,
)

pytestmark = pytest.mark.docker

REPEATS = 2
CASES = [(layer, scenario) for layer in ("L0", "L1", "L3") for scenario in SCENARIOS]


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Measurements:
    return measure_cases("openai-python", CASES, tmp_path_factory.mktemp("measurements"), REPEATS)


@pytest.fixture(scope="module")
def golden(measurements: Measurements) -> dict[str, Any]:
    return golden_table("openai-python", measurements)


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_result_is_valid_and_canonical(
    measurements: Measurements, layer: str, scenario: str
) -> None:
    measurement = measurements[layer, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: Measurements,
    golden: dict[str, Any],
    layer: str,
    scenario: str,
) -> None:
    assert measurements[layer, scenario].summary["outcomes"] == golden[layer][scenario]


@pytest.mark.parametrize(("layer", "scenario"), CASES)
def test_repeats_agree(measurements: Measurements, layer: str, scenario: str) -> None:
    summary = measurements[layer, scenario].summary
    assert summary["flaky_checks"] == []
    # measure() already refused a mock journal that differs between repeats.
    for signal, fields in summary["otlp_varying"].items():
        unexpected = [f for f in fields if not VOLATILE.search(f)]
        assert not unexpected, f"{signal} varies beyond times and ids: {unexpected}"


def test_native_layers_emit_nothing(measurements: Measurements) -> None:
    """The SDK has no OpenTelemetry support: L0, and L1 with its debug logging, export nothing."""
    for (layer, _), measurement in measurements.items():
        if layer in ("L0", "L1"):
            for outcome in measurement.outcomes:
                sizes = {a["kind"]: a["size_bytes"] for a in outcome.index["artifacts"]}
                assert sizes["otlp-traces"] == sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


def test_l1_turns_on_the_sdk_debug_log(measurements: Measurements) -> None:
    """L1's setting takes effect: the SDK logs its requests to stderr, and nothing else."""
    for (layer, _), measurement in measurements.items():
        for outcome in measurement.outcomes:
            logged = b"openai._base_client" in outcome.execution.stderr
            assert logged == (layer == "L1")


def test_runs_record_the_image_and_lock(measurements: Measurements) -> None:
    subject = load_subject("openai-python")
    for (layer, _), measurement in measurements.items():
        lock = subject.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
