"""openai-python measured for real: image, sandbox, repeats, scoring (ADR-0013).

Every layer and scenario is measured with two repeats. The outcomes are compared with a small
golden table (check to capability and conformance outcome), never with evidence digests, so the
golden changes only when what the subject emits, or how it is scored, changes.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from tests.sandbox.measure_helpers import VOLATILE, Subjects, scenarios, span_scopes

pytestmark = pytest.mark.docker

SUBJECT = "openai-python"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L1", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    cases = {SUBJECT: [(layer, scenario) for _, layer, scenario in CASES]}
    return Subjects(tmp_path_factory.mktemp("measurements"), cases, REPEATS)


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_result_is_valid_and_canonical(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    measurement = measurements[subject][layer, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    outcomes = measurements[subject][layer, scenario].summary["outcomes"]
    assert outcomes == measurements.golden(subject)[layer][scenario]


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_repeats_agree(measurements: Subjects, subject: str, layer: str, scenario: str) -> None:
    summary = measurements[subject][layer, scenario].summary
    assert summary["flaky_checks"] == []
    # measure() already refused a mock journal that differs between repeats.
    for signal, fields in summary["otlp_varying"].items():
        unexpected = [f for f in fields if not VOLATILE.search(f)]
        assert not unexpected, f"{signal} varies beyond times and ids: {unexpected}"


@pytest.mark.parametrize("subject", [SUBJECT])
def test_native_layers_emit_nothing(measurements: Subjects, subject: str) -> None:
    """The SDK has no OpenTelemetry support: L0, and L1 with its debug logging, export nothing."""
    for (layer, _), measurement in measurements[subject].items():
        if layer in ("L0", "L1"):
            for outcome in measurement.outcomes:
                sizes = {a["kind"]: a["size_bytes"] for a in outcome.index["artifacts"]}
                assert sizes["otlp-traces"] == sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l1_turns_on_the_sdk_debug_log(measurements: Subjects, subject: str) -> None:
    """L1's setting takes effect: the SDK logs its requests to stderr, and nothing else."""
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            logged = b"openai._base_client" in outcome.execution.stderr
            assert logged == (layer == "L1")


@pytest.mark.parametrize("subject", [SUBJECT])
def test_zero_code_bundle_traces_only_http(measurements: Subjects, subject: str) -> None:
    """L3-auto (ADR-0019): the bundle installs openai-v2, but it does not load with openai 3
    (it imports httpx, openai 3 uses httpx2), so only the httpx instrumentation's spans arrive."""
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject]["L3-auto", scenario].outcomes:
            assert span_scopes(outcome) == {"opentelemetry.instrumentation.httpx"}, scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
