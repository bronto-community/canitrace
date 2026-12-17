"""spring-ai-java measured for real: image, sandbox, repeats, scoring (ADR-0013, ADR-0032).

Every layer and scenario is measured with two repeats against the OpenAI Chat Completions mock,
the same calls as openai-python. The outcomes are compared with a small golden table (check to
capability and conformance outcome), never with evidence digests. OBI is measured by
test_measure_obi.py, like every subject's.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
import re
from typing import Any

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from canitrace.rubric import DEFAULT_API
from canitrace.runner.execute import Outcome
from tests.sandbox.measure_helpers import (
    VOLATILE,
    Subjects,
    requests,
    scenarios,
    span_scopes,
    spans_by_content,
)

pytestmark = pytest.mark.docker

SUBJECT = "spring-ai-java"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L1", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
SPRING = "org.springframework.boot"
"""The scope of every span Spring Boot's Micrometer bridge exports."""
AGENT_OKHTTP = "io.opentelemetry.okhttp-3.0"
SCOPES = {
    (SUBJECT, "L0"): {SPRING},
    (SUBJECT, "L1"): {SPRING},
    (SUBJECT, "L3-auto"): {SPRING, AGENT_OKHTTP, "io.opentelemetry.java-http-client"},
}
"""The scopes the spans come from, and no others. Spring AI's observations (ChatClient, advisors,
the chat model call, the OkHttp request) all come through Spring Boot's bridge. The agent adds
its OkHttp span for the same request, and a span for Micrometer's own OTLP metrics export, which
uses the JDK's HTTP client."""
AGENT_VOLATILE = re.compile(
    r"\[(network\.(peer|local)\.address|network\.(peer|local)\.port|thread\.(id|name)"
    r"|container\.id|host\.(name|id)|process\.command_args)\]\.\w+Value"
    r"|\[process\.command_args\]\.arrayValue.*$"
    r"|logRecords\[\]\.(body|attributes\[.*\])\..*$"
)
"""The agent's spans, resource and logs also carry addresses, ports and threads Docker and the JVM
pick per run, and the application's start-up log lines, which name timings."""


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    cases = {SUBJECT: [(layer, scenario) for _, layer, scenario in CASES]}
    return Subjects(tmp_path_factory.mktemp("measurements"), cases, REPEATS)


def _spans(outcome: Outcome) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for line in (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8").splitlines():
        for resource in json.loads(line)["resourceSpans"]:
            for scope in resource["scopeSpans"]:
                found += [(scope["scope"].get("name", ""), span) for span in scope["spans"]]
    return found


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_result_is_valid_and_canonical(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    measurement = measurements[subject][layer, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)
    assert measurement.result["scenario"].get("api", DEFAULT_API) == DEFAULT_API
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
    """Spans vary only in times, ids and addresses. The order of the spans in Spring Boot's
    batch export varies from run to run, so spans are compared as a set.
    Metrics are not compared field by field: Micrometer's timers and the agent's JVM metrics carry
    durations and counts that differ from run to run by nature; the golden pins what they carry.
    The agent's logs are the application's start-up lines, with timings."""
    measurement = measurements[subject][layer, scenario]
    assert measurement.summary["flaky_checks"] == []
    volatile = re.compile(f"{VOLATILE.pattern}|{AGENT_VOLATILE.pattern}")
    first, *others = [spans_by_content(o, volatile) for o in measurement.outcomes]
    assert all(other == first for other in others)
    logs = measurement.summary["otlp_varying"]["logs"]
    unexpected = [f for f in logs if not (VOLATILE.search(f) or AGENT_VOLATILE.search(f))]
    assert layer == "L3-auto" or not unexpected, f"logs vary: {unexpected}"


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject][layer, scenario].outcomes:
            assert span_scopes(outcome) == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_the_agent_detaches_spring_boots_spans_from_their_parents(
    measurements: Subjects, subject: str
) -> None:
    """Without the agent, Spring AI's chat span is a child of the ChatClient's and the OkHttp
    span a child of the chat span. With the agent attached every span Spring Boot exports is a
    root: the agent's context bridge does not carry the spans of the application's own SDK
    (ADR-0032). The agent's OkHttp span is a root too, so each request (one per turn of the
    scenario) has two CLIENT spans in unrelated traces."""
    for scenario in scenarios(SUBJECT):
        for layer in ("L0", "L3-auto"):
            measurement = measurements[subject][layer, scenario]
            for outcome in measurement.outcomes:
                spans = _spans(outcome)
                spring = [span for scope, span in spans if scope == SPRING]
                parents = [bool(span.get("parentSpanId")) for span in spring]
                if layer == "L0":
                    assert parents.count(False) == 1, scenario  # the ChatClient's span
                else:
                    assert not any(parents), scenario
                    to_mock = [
                        span
                        for _, span in spans
                        if span["kind"] == 3  # SPAN_KIND_CLIENT
                        and any(
                            a["key"] in ("server.address", "host")
                            and a["value"] == {"stringValue": "mock"}
                            for a in span["attributes"]
                        )
                    ]
                    assert len(to_mock) == 2 * requests(measurement), scenario


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l1_logs_prompts_and_completions_to_the_console(
    measurements: Subjects, subject: str
) -> None:
    """L1's options take effect: Spring AI logs the prompt and the completion (empty on an
    error, which it logs too) through the application's log, which goes to the console
    (stdout); Spring Boot exports no logs. No other layer logs them."""
    for (layer, scenario), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            stdout = outcome.execution.stdout
            for line in (b"Chat Model Prompt Content:", b"Chat Model Completion:"):
                assert (line in stdout) == (layer == "L1"), (layer, scenario)
            assert (b"Traced Error:" in stdout) == ((layer, scenario) == ("L1", "chat.error"))


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_chat_completions_route(measurements: Subjects, subject: str) -> None:
    """Spring AI's OpenAI client is the official openai-java SDK, and Micrometer's OkHttp
    observation propagates trace context in every layer."""
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            assert [(e["path"], e["violation"]) for e in entries] == [
                ("/v1/chat/completions", None)
            ] * requests(measurement)
            for request in (e["request"] for e in entries):
                assert request["user_agent"] == "spring-ai-openai"
                assert request["x_stainless"]["x-stainless-lang"] == "java"
                assert request["x_stainless"]["x-stainless-retry-count"] == "0"
                assert "traceparent" in request["header_names"], layer


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l3_auto_runs_the_agent(measurements: Subjects, subject: str) -> None:
    version = load_subject(subject).layers["L3-auto"].packages[0].version
    for scenario in scenarios(SUBJECT):
        for outcome in measurements[subject]["L3-auto", scenario].outcomes:
            stderr = (outcome.run_dir / "stderr.txt").read_text("utf-8")
            assert f"opentelemetry-javaagent - version: {version}" in stderr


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
        assert {m["scenario"].get("api", DEFAULT_API) for m in manifests} == {DEFAULT_API}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
