"""bedrock-python measured for real: image, sandbox, repeats, scoring (ADR-0013, ADR-0022).

Every layer and scenario is measured with two repeats against the Bedrock Converse mock. The
outcomes are compared with a small golden table (check to capability and conformance outcome),
never with evidence digests, so the golden changes only when what the subject emits, or how it is
scored, changes.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from tests.sandbox.measure_helpers import VOLATILE, Subjects, otlp_sizes, scenarios, span_scopes

pytestmark = pytest.mark.docker

SUBJECT = "bedrock-python"
API = "aws.bedrock.converse"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
SCOPES = {
    ("bedrock-python", "L3"): {"opentelemetry.instrumentation.genai.bedrock"},
    ("bedrock-python", "L3-auto"): {"opentelemetry.instrumentation.botocore.bedrock-runtime"},
}
"""The instrumentation scopes each layer's spans come from, and no others. The zero-code bundle
(L3-auto, ADR-0019) also instruments urllib3, which botocore sends its requests with, but the
botocore instrumentation suppresses HTTP spans under its own, so its Converse span is the only
one."""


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
    assert measurement.result["scenario"]["api"] == API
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


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject][layer, scenario].outcomes:
            assert span_scopes(outcome) == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l0_emits_nothing(measurements: Subjects, subject: str) -> None:
    """boto3 has no telemetry of its own: the application's SDK receives nothing."""
    for scenario in scenarios(SUBJECT):
        for sizes in otlp_sizes(measurements[subject]["L0", scenario]):
            assert sizes["otlp-traces"] == sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_converse_route(measurements: Subjects, subject: str) -> None:
    for measurement in measurements[subject].values():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            path = "/model/amazon.nova-micro-v1%3A0/converse"
            # One request per model call; the tool and agent scenarios make several.
            assert {(e["path"], e["violation"]) for e in entries} == {(path, None)}
            request = entries[0]["request"]
            assert request["user_agent"].startswith("Boto3/")
            # Retries off: one attempt with no budget for another.
            assert request["amz_sdk"] == {"amz-sdk-request": "attempt=1; max=1"}
            assert "authorization" in request["header_names"]  # signed, by name only


@pytest.mark.parametrize("subject", [SUBJECT])
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert {m["scenario"].get("api") for m in manifests} == {API}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
