"""azure-openai-python measured for real: image, sandbox, repeats, scoring (ADR-0013, ADR-0025).

Every layer and scenario is measured with two repeats against the Azure OpenAI mock, which the
subject calls by an Azure-shaped host name. The outcomes are compared with a small golden table
(check to capability and conformance outcome), never with evidence digests, so the golden changes
only when what the subject emits, or how it is scored, changes.

To update the golden after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from canitrace.runner.plan import AZURE_OPENAI_HOST
from tests.sandbox.measure_helpers import VOLATILE, Subjects, otlp_sizes, scenarios, span_scopes

pytestmark = pytest.mark.docker

SUBJECT = "azure-openai-python"
API = "azure.ai.openai.chat_completions"
REPEATS = 2
CASES = [
    (SUBJECT, layer, scenario)
    for layer in ("L0", "L1", "L3", "L3-auto")
    for scenario in scenarios(SUBJECT)
]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""
SCOPES = {
    (SUBJECT, "L3"): {"opentelemetry.instrumentation.genai.openai"},
    (SUBJECT, "L3-auto"): {"opentelemetry.instrumentation.httpx"},
}
"""The instrumentation scopes each layer's spans come from, and no others. The zero-code bundle
(L3-auto, ADR-0019) installs openai-v2, which does not load with openai 3 (it imports httpx), so
only the httpx2 client span of opentelemetry-instrumentation-httpx arrives, as for openai-python."""


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    cases = {SUBJECT: [(layer, scenario) for _, layer, scenario in CASES]}
    return Subjects(tmp_path_factory.mktemp("measurements"), cases, REPEATS)


def _spans(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> list[dict[str, object]]:
    """The attributes of every span of every repeat, by key."""
    found: list[dict[str, object]] = []
    for outcome in measurements[subject][layer, scenario].outcomes:
        traces = (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8")
        for line in traces.splitlines():
            for resource in json.loads(line)["resourceSpans"]:
                for scope in resource["scopeSpans"]:
                    for span in scope["spans"]:
                        found.append(
                            {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}
                        )
    return found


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


@pytest.mark.parametrize(("subject", "layer"), [(SUBJECT, "L0"), (SUBJECT, "L1")])
def test_native_layers_emit_nothing(measurements: Subjects, subject: str, layer: str) -> None:
    """The SDK has no OpenTelemetry support: L0, and L1 with its debug logging, export nothing."""
    for scenario in scenarios(SUBJECT):
        for sizes in otlp_sizes(measurements[subject][layer, scenario]):
            assert sizes["otlp-traces"] == sizes["otlp-metrics"] == sizes["otlp-logs"] == 0


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l1_turns_on_the_sdk_debug_log(measurements: Subjects, subject: str) -> None:
    for (layer, _), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            assert (b"openai._base_client" in outcome.execution.stderr) == (layer == "L1")


@pytest.mark.parametrize("subject", [SUBJECT])
def test_l3_names_the_provider_openai_at_the_azure_host(
    measurements: Subjects, subject: str
) -> None:
    """The finding this subject exists for (ADR-0025): the instrumentation sees the Azure host
    and still names the provider ``openai``, not ``azure.ai.openai``."""
    for scenario in scenarios(SUBJECT):
        spans = _spans(measurements, subject, "L3", scenario)
        assert spans, scenario
        for attributes in spans:
            assert attributes["server.address"] == AZURE_OPENAI_HOST
            assert attributes["gen_ai.provider.name"] == "openai"


@pytest.mark.parametrize("subject", [SUBJECT])
def test_requests_reach_the_v1_route_by_the_azure_host(
    measurements: Subjects, subject: str
) -> None:
    for measurement in measurements[subject].values():
        for outcome in measurement.outcomes:
            journal = (outcome.run_dir / "mock-journal.jsonl").read_text("utf-8").splitlines()
            entries = [json.loads(line) for line in journal]
            path = "/openai/v1/chat/completions"
            # One request per model call; the tool and agent scenarios make several.
            assert {(e["path"], e["violation"]) for e in entries} == {(path, None)}
            request = entries[0]["request"]
            assert request["model"] == "gpt-5-mini"
            assert request["user_agent"].startswith("OpenAI/Python")
            assert "authorization" in request["header_names"]  # by name only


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
