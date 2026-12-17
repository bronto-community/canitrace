"""bedrock-java measured for real: image, sandbox, repeats, scoring (ADR-0022, ADR-0032).

Every layer and scenario is measured with two repeats against the Bedrock Converse mock, the same
call as bedrock-python. The outcomes are compared with a small golden table (check to capability
and conformance outcome), never with evidence digests. OBI is measured by test_measure_obi.py,
like every subject's.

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
    requests,
    scenarios,
    span_scopes,
    spans_by_content,
)

pytestmark = pytest.mark.docker

SUBJECT = "bedrock-java"
API = "aws.bedrock.converse"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
AWS_SDK_SCOPE = "io.opentelemetry.aws-sdk-2.2"
SCOPES = {
    (SUBJECT, "L0"): set[str](),
    (SUBJECT, "L3"): {AWS_SDK_SCOPE},
    (SUBJECT, "L3-auto"): {AWS_SDK_SCOPE},
}
"""The scopes the spans come from, and no others. L3's instrumentation reports through the
global OpenTelemetry L0's set-up class sets. The agent's AWS SDK module is the same
instrumentation, and it adds no HTTP span for the SDK's Apache 5 client."""
AGENT_VOLATILE = re.compile(
    r"\[(network\.(peer|local)\.address|network\.(peer|local)\.port|thread\.(id|name)"
    r"|container\.id|host\.(name|id)|process\.command_args|aws\.request_id)\]\.\w+Value"
    r"|\[process\.command_args\]\.arrayValue.*$"
    r"|logRecords\[\]\.(body|attributes\[.*\])\..*$"
)
"""Addresses, ports and threads Docker and the JVM pick per run, the agent's start-up log lines,
and the request id the SDK generates when the mock sends none."""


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
    assert measurement.result["subject"]["language"] == "java"
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    outcomes = measurements[subject][layer, scenario].summary["outcomes"]
    assert outcomes == measurements.golden(subject)[layer][scenario]


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_repeats_agree(measurements: Subjects, subject: str, layer: str, scenario: str) -> None:
    """Spans vary only in times, ids and addresses, compared as a set: the order of a batch
    export varies. Metrics carry values that differ from run to run by nature; the golden pins
    what they carry."""
    measurement = measurements[subject][layer, scenario]
    assert measurement.summary["flaky_checks"] == []
    volatile = re.compile(f"{VOLATILE.pattern}|{AGENT_VOLATILE.pattern}")
    first, *others = [spans_by_content(o, volatile) for o in measurement.outcomes]
    assert all(other == first for other in others)


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject][layer, scenario].outcomes:
            assert span_scopes(outcome) == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_converse_route(measurements: Subjects, subject: str) -> None:
    """One Converse request per turn of the scenario, from the SDK's Apache 5 client; the AWS SDK
    instrumentation propagates with X-Ray's header (its README), never `traceparent`."""
    version = load_subject(subject).package.version
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            assert [(e["path"], e["violation"]) for e in entries] == [
                ("/model/amazon.nova-micro-v1%3A0/converse", None)
            ] * requests(measurement)
            for request in (e["request"] for e in entries):
                assert request["user_agent"].startswith(f"aws-sdk-java/{version} ")
                assert "md/http#Apache5" in request["user_agent"]
                assert "traceparent" not in request["header_names"]
                assert ("x-amzn-trace-id" in request["header_names"]) == (layer != "L0")


@pytest.mark.parametrize("subject", [SUBJECT])
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert {m["lock"]["format"] for m in manifests} == {"gradle-lockfile"}
        assert {m["environment"]["runtime"]["name"] for m in manifests} == {"java"}
        assert {m["scenario"]["api"] for m in manifests} == {API}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
