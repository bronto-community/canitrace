"""anthropic-node measured for real: image, sandbox, repeats, scoring (ADR-0013, ADR-0026).

Every layer and scenario is measured with two repeats against the Anthropic Messages mock, the
same calls as anthropic-python. The outcomes are compared with a small golden table (check to
capability and conformance outcome), never with evidence digests. OBI is measured by
test_measure_obi.py, like every subject's.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
import re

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

SUBJECT = "anthropic-node"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L1", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
SDK_SCOPE = "com.anthropic.sdk.typescript"
SCOPES = {
    (SUBJECT, "L0"): {SDK_SCOPE},
    (SUBJECT, "L1"): {SDK_SCOPE},
    (SUBJECT, "L3"): {SDK_SCOPE},
    (SUBJECT, "L3-auto"): {
        SDK_SCOPE,
        "@opentelemetry/instrumentation-net",
        "@opentelemetry/instrumentation-undici",
    },
}
"""The instrumentation scopes each layer's spans come from, and no others. In L3 the released
instrumentation declines the SDK, so only the SDK's own spans remain. The zero-code bundle
(L3-auto) has nothing for anthropic; it adds a span for the fetch (undici) and for its TCP
connection next to the SDK's."""
BUNDLE_VOLATILE = re.compile(
    r"\[(network\.(peer|local)\.address|network\.local\.port|container\.id)\]\.\w+Value$"
)
"""The bundle's spans and resource also carry the containers' addresses on the run's network and
an ephemeral port, which Docker picks per run, and the container's id."""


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
    assert measurement.result["subject"]["language"] == "javascript"
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    outcomes = measurements[subject][layer, scenario].summary["outcomes"]
    assert outcomes == measurements.golden(subject)[layer][scenario]


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_repeats_agree(measurements: Subjects, subject: str, layer: str, scenario: str) -> None:
    """Spans and logs vary only in times, ids and addresses. The bundle's runtime metrics (event
    loop, heap, GC) differ from run to run by nature; the golden pins what its metrics carry."""
    summary = measurements[subject][layer, scenario].summary
    assert summary["flaky_checks"] == []
    for signal, fields in summary["otlp_varying"].items():
        if layer == "L3-auto" and signal == "metrics":
            continue
        unexpected = [f for f in fields if not (VOLATILE.search(f) or BUNDLE_VOLATILE.search(f))]
        assert not unexpected, f"{signal} varies beyond times, ids and addresses: {unexpected}"


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject][layer, scenario].outcomes:
            assert span_scopes(outcome) == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_native_layers_emit_only_traces(measurements: Subjects, subject: str) -> None:
    """The SDK's own tracing has no metrics or logs; its debug log stays on the console."""
    for layer in ("L0", "L1", "L3"):
        for scenario in scenarios(SUBJECT):
            for sizes in otlp_sizes(measurements[subject][layer, scenario]):
                assert sizes["otlp-traces"] > 0
                assert sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l1_turns_on_the_sdk_debug_log(measurements: Subjects, subject: str) -> None:
    """L1's setting takes effect: the SDK logs its requests to the console (stdout), with the
    key redacted, and no other layer does."""
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            logged = b"] sending request {" in outcome.execution.stdout
            assert logged == (layer == "L1")
            if logged:
                assert b"authorization: '***'" in outcome.execution.stdout


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l3_instrumentation_declines_the_sdk_version(measurements: Subjects, subject: str) -> None:
    """The driver went ahead only because the installed SDK is outside every range the
    instrumentation's release supports (ADR-0023, ADR-0026), which it says on stderr; any other
    reason fails the run (exit 3)."""
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject]["L3", scenario].outcomes:
            stderr = (outcome.run_dir / "stderr.txt").read_text("utf-8")
            assert "@opentelemetry/instrumentation-anthropic is installed and declines" in stderr
            assert '[">=0.65.0 <0.134.0"]' in stderr


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_anthropic_route(measurements: Subjects, subject: str) -> None:
    for measurement in measurements[subject].values():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            assert [(e["path"], e["violation"]) for e in entries] == [
                ("/v1/messages", None)
            ] * requests(measurement)
            for request in (e["request"] for e in entries):
                assert request["user_agent"].startswith("Anthropic/JS ")
                assert request["x_stainless"]["x-stainless-runtime"] == "node"
                assert "traceparent" in request["header_names"]  # by name only


@pytest.mark.parametrize("subject", [SUBJECT])
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert {m["lock"]["format"] for m in manifests} == {"npm-package-lock"}
        assert {m["environment"]["runtime"]["name"] for m in manifests} == {"node"}
        assert {m["scenario"].get("api") for m in manifests} == {"anthropic.messages"}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
