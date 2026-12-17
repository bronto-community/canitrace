"""anthropic-python measured for real: image, sandbox, repeats, scoring (ADR-0013, ADR-0018).

Every layer and scenario is measured with two repeats against the Anthropic Messages mock. The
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
from tests.sandbox.measure_helpers import (
    VOLATILE,
    Subjects,
    otlp_sizes,
    requests,
    scenarios,
    span_scopes,
)

pytestmark = pytest.mark.docker

SUBJECT = "anthropic-python"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L1", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
SCOPES = {
    ("anthropic-python", "L0"): {"com.anthropic.sdk.python"},
    ("anthropic-python", "L1"): {"com.anthropic.sdk.python"},
    ("anthropic-python", "L3"): {"opentelemetry.instrumentation.genai.anthropic"},
    ("anthropic-python", "L3-auto"): {
        "com.anthropic.sdk.python",
        "opentelemetry.instrumentation.httpx",
    },
}
"""The instrumentation scopes each layer's spans come from, and no others: in L3 the SDK's own
tracing is off, so the instrumentation's spans are the only ones. The zero-code bundle (L3-auto,
ADR-0019) has nothing for anthropic and leaves the SDK's tracing on, next to its httpx spans."""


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
    assert measurement.result["scenario"]["api"] == "anthropic.messages"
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
def test_native_layers_emit_only_traces(measurements: Subjects, subject: str) -> None:
    """The SDK's own tracing has no metrics or logs; debug logging stays on stderr."""
    for layer in ("L0", "L1"):
        for scenario in scenarios(SUBJECT):
            for sizes in otlp_sizes(measurements[subject][layer, scenario]):
                assert sizes["otlp-traces"] > 0
                assert sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l1_turns_on_the_sdk_debug_log(measurements: Subjects, subject: str) -> None:
    """L1's setting takes effect: the SDK logs its requests to stderr, and nothing else does."""
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            logged = b"anthropic._base_client" in outcome.execution.stderr
            assert logged == (layer == "L1")


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_anthropic_route(measurements: Subjects, subject: str) -> None:
    for measurement in measurements[subject].values():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            assert [(e["path"], e["violation"]) for e in entries] == [
                ("/v1/messages", None)
            ] * requests(measurement)
            for entry in entries:
                assert entry["request"]["user_agent"].startswith("Anthropic/Python")


@pytest.mark.parametrize("subject", [SUBJECT])
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert {m["scenario"].get("api") for m in manifests} == {"anthropic.messages"}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
