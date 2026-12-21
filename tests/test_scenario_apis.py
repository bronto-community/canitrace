"""One scenario, several provider APIs: documents, truth, wiring and scoring (ADR-0018,
ADR-0022, ADR-0023)."""

import json
from pathlib import Path
from typing import Any

import pytest

from canitrace.documents import DocumentError, validate
from canitrace.rubric import (
    DEFAULT_API,
    load_rubric,
    load_scenario,
    manifest_api,
    scenario_apis,
    scenario_file,
    scenario_versions,
    unreported_keys,
)
from canitrace.runner.evidence import scenario_document
from canitrace.runner.plan import (
    AWS_REGION,
    AZURE_OPENAI_HOST,
    DUMMY_API_KEY,
    DUMMY_AWS_ACCESS_KEY_ID,
    RESERVED_ENV,
    make_plan,
    subject_env,
)
from canitrace.scoring import Repeat, ScoringError, score, true_values
from canitrace.site.layer import expected
from tests import otlp_build as b
from tests.runner_helpers import make_inputs, make_spec
from tests.test_scoring import COMMIT, RUBRIC, evidence_index, manifest

Doc = dict[str, Any]
ANTHROPIC = "anthropic.messages"
BEDROCK = "aws.bedrock.converse"
AZURE = "azure.ai.openai.chat_completions"
GEMINI = "gcp.gemini.generate_content"
RESPONSES = "openai.responses"

# --- documents ----------------------------------------------------------------------------


def test_every_scenario_has_a_document_for_each_api() -> None:
    for scenario_id, version in scenario_versions().items():
        apis = [ANTHROPIC, BEDROCK, AZURE, GEMINI, DEFAULT_API, RESPONSES]
        assert scenario_apis(scenario_id, version) == apis
        for api in apis:
            document = load_scenario(scenario_id, version, api)
            assert (document["id"], document["version"], document["api"]) == (
                scenario_id,
                version,
                api,
            )


def test_default_api_keeps_its_file_names() -> None:
    assert scenario_file("chat.basic", 1) == "chat.basic.v1.json"
    assert scenario_file("chat.basic", 1, ANTHROPIC) == "chat.basic.v1.anthropic.messages.json"


def test_a_missing_api_document_is_refused() -> None:
    with pytest.raises(DocumentError, match=r"for other\.api"):
        load_scenario("chat.basic", 1, "other.api")


def test_rubric_checks_every_apis_truth(monkeypatch: pytest.MonkeyPatch) -> None:
    import canitrace.rubric

    truth = load_scenario("chat.basic", 1, ANTHROPIC)["truth"]
    stripped = {k: v for k, v in truth.items() if k != "response_id"}
    original = canitrace.rubric.load_scenario

    def fake(scenario_id: str, version: int, api: str = DEFAULT_API) -> Doc:
        document = original(scenario_id, version, api)
        if api == ANTHROPIC and scenario_id == "chat.basic":
            return {**document, "truth": stripped}
        return document

    monkeypatch.setattr(canitrace.rubric, "load_scenario", fake)
    canitrace.rubric.load_rubric.cache_clear()
    try:
        with pytest.raises(DocumentError, match=r"chat.basic \(anthropic.messages\) has no"):
            load_rubric("1")
    finally:
        canitrace.rubric.load_rubric.cache_clear()


def test_anthropic_truth_follows_the_conventions() -> None:
    cached = load_scenario("chat.cached", 1, ANTHROPIC)["truth"]
    # semconv 1.41.0, Anthropic: gen_ai.usage.input_tokens = input_tokens +
    # cache_read_input_tokens + cache_creation_input_tokens.
    assert cached["input_tokens"] == 1310
    assert cached["cache_read_input_tokens"] == 1280
    assert cached["provider"] == "anthropic"
    # Anthropic's stop reason, and the form the OpenTelemetry instrumentation normalises it to.
    assert true_values(cached, "finish_reasons") == [["end_turn"], ["stop"]]
    assert true_values(load_scenario("chat.cached", 1)["truth"], "finish_reasons") == [["stop"]]


def test_bedrock_truth_follows_the_conventions() -> None:
    cached = load_scenario("chat.cached", 1, BEDROCK)["truth"]
    # semconv 1.41.0: gen_ai.usage.input_tokens includes cached tokens; Bedrock's inputTokens
    # leaves them out (the mock serves 30), its cacheReadInputTokens has them.
    assert (cached["input_tokens"], cached["cache_read_input_tokens"]) == (1310, 1280)
    assert cached["provider"] == "aws.bedrock"
    assert true_values(cached, "finish_reasons") == [["end_turn"], ["stop"]]
    # Converse has no response id and does not name the model that answered.
    assert unreported_keys(cached) == {"response_id", "response_model"}
    assert not {"response_id", "response_model"} & set(cached)


def test_gemini_truth_follows_the_conventions() -> None:
    for scenario_id in ("chat.basic", "chat.cached", "chat.error"):
        truth = load_scenario(scenario_id, 1, GEMINI)["truth"]
        # semconv 1.41.0: gcp.gemini is the Gemini Developer API (generativelanguage.googleapis.com)
        # and generate_content the operation "such as Gemini Generate Content".
        assert (truth["provider"], truth["operation"]) == ("gcp.gemini", "generate_content")
        assert truth["request_model"] == "gemini-3.5-flash-lite"
    cached = load_scenario("chat.cached", 1, GEMINI)["truth"]
    # Gemini's promptTokenCount already includes the cached tokens, as the conventions ask.
    assert (cached["input_tokens"], cached["cache_read_input_tokens"]) == (1310, 1280)
    # Gemini's finish reason, and the form the OpenTelemetry instrumentation lowercases it to.
    assert true_values(cached, "finish_reasons") == [["STOP"], ["stop"]]
    assert unreported_keys(cached) == frozenset()


def test_azure_openai_truth_follows_the_conventions() -> None:
    for scenario_id in ("chat.basic", "chat.cached", "chat.error"):
        truth = load_scenario(scenario_id, 1, AZURE)["truth"]
        # semconv 1.41.0: azure.ai.openai is Azure OpenAI. The request names a deployment.
        assert (truth["provider"], truth["operation"]) == ("azure.ai.openai", "chat")
        assert truth["request_model"] == "gpt-5-mini"
    cached = load_scenario("chat.cached", 1, AZURE)["truth"]
    # As OpenAI's: prompt_tokens includes the cached tokens.
    assert (cached["input_tokens"], cached["cache_read_input_tokens"]) == (1310, 1280)
    assert cached["response_model"] == "gpt-5-mini-2025-08-07"
    assert unreported_keys(cached) == frozenset()


def test_a_truth_key_cannot_be_both_given_and_unreported(tmp_path: Path) -> None:
    import canitrace.rubric

    document = dict(load_scenario("chat.basic", 1, BEDROCK))
    document["truth"] = {**document["truth"], "response_id": "x"}
    resource = tmp_path / scenario_file("chat.basic", 1, BEDROCK)
    resource.write_text(json.dumps(document), "utf-8")
    original = canitrace.rubric.files
    canitrace.rubric.load_scenario.cache_clear()
    try:
        canitrace.rubric.files = lambda _package: tmp_path  # type: ignore[assignment]
        with pytest.raises(DocumentError, match="both given and unreported"):
            load_scenario("chat.basic", 1, BEDROCK)
    finally:
        canitrace.rubric.files = original
        canitrace.rubric.load_scenario.cache_clear()


@pytest.mark.parametrize("api", ["other.api", DEFAULT_API])
def test_manifest_scenario_names_only_a_non_default_api(api: str) -> None:
    document = json.loads(
        (Path(__file__).parent / "fixtures" / "documents" / "run-manifest.json").read_text()
    )
    document["scenario"]["api"] = api
    with pytest.raises(DocumentError):
        validate(document)


# --- the runner ---------------------------------------------------------------------------


def test_anthropic_wiring() -> None:
    env = dict(subject_env(make_spec(scenario_api=ANTHROPIC)))
    assert env["ANTHROPIC_BASE_URL"] == "http://mock:8080"
    assert env["ANTHROPIC_API_KEY"] == DUMMY_API_KEY
    assert "OPENAI_BASE_URL" not in env
    assert env["CANITRACE_REQUEST_MODEL"] == "mock-chat"
    assert {"ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"} <= RESERVED_ENV


def test_bedrock_wiring() -> None:
    env = dict(subject_env(make_spec(scenario_api=BEDROCK)))
    assert env["AWS_ENDPOINT_URL_BEDROCK_RUNTIME"] == "http://mock:8080"
    assert env["AWS_ACCESS_KEY_ID"] == DUMMY_AWS_ACCESS_KEY_ID
    assert env["AWS_DEFAULT_REGION"] == env["AWS_REGION"] == AWS_REGION == "us-east-1"
    assert "AWS_SECRET_ACCESS_KEY" in env
    assert not {"OPENAI_BASE_URL", "ANTHROPIC_BASE_URL"} & set(env)
    assert env["CANITRACE_REQUEST_MODEL"] == "amazon.nova-micro-v1:0"
    wiring = {
        "AWS_ACCESS_KEY_ID",
        "AWS_DEFAULT_REGION",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        "AWS_REGION",
        "AWS_SECRET_ACCESS_KEY",
    }
    assert wiring <= RESERVED_ENV


def test_gemini_wiring() -> None:
    env = dict(subject_env(make_spec(scenario_api=GEMINI)))
    # The SDK appends /v1/models/{model}:generateContent to the base URL.
    assert env["GOOGLE_GEMINI_BASE_URL"] == "http://mock:8080"
    assert env["GEMINI_API_KEY"] == DUMMY_API_KEY
    assert not {"GOOGLE_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL"} & set(env)
    assert env["CANITRACE_REQUEST_MODEL"] == "gemini-3.5-flash-lite"
    reserved = {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GEMINI_BASE_URL",
        "GOOGLE_GENAI_API_VERSION",
        "GOOGLE_GENAI_USE_VERTEXAI",
    }
    assert reserved <= RESERVED_ENV


def test_azure_openai_wiring() -> None:
    env = dict(subject_env(make_spec(scenario_api=AZURE)))
    # The driver appends /openai/v1/ to the endpoint, as Microsoft's samples do.
    assert env["AZURE_OPENAI_ENDPOINT"] == f"http://{AZURE_OPENAI_HOST}:8080"
    assert AZURE_OPENAI_HOST.endswith(".openai.azure.com")
    assert env["AZURE_OPENAI_API_KEY"] == DUMMY_API_KEY
    assert not {"OPENAI_BASE_URL", "OPENAI_API_KEY", "ANTHROPIC_BASE_URL"} & set(env)
    assert env["CANITRACE_REQUEST_MODEL"] == "gpt-5-mini"
    reserved = {
        "AZURE_OPENAI_AD_TOKEN",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
        "OPENAI_API_VERSION",
    }
    assert reserved <= RESERVED_ENV


def test_mock_answers_to_an_azure_host_only_for_azure(tmp_path: Path) -> None:
    azure = make_plan(make_spec(scenario_api=AZURE), make_inputs(tmp_path)).mock.argv
    plain = make_plan(make_spec(), make_inputs(tmp_path)).mock.argv
    aliases = [a for a in azure if a.startswith("--network-alias=")]
    assert aliases == ["--network-alias=mock", f"--network-alias={AZURE_OPENAI_HOST}"]
    assert [a for a in plain if a.startswith("--network-alias=")] == ["--network-alias=mock"]


def test_openai_wiring_is_unchanged() -> None:
    names = [name for name, _ in subject_env(make_spec())]
    assert names[:6] == [
        "CANITRACE_REQUEST_MODEL",
        "CANITRACE_SCENARIO",
        "CANITRACE_SCENARIO_VERSION",
        "HOME",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
    ]


def test_mock_is_told_the_api_only_when_not_the_default(tmp_path: Path) -> None:
    plain = make_plan(make_spec(), make_inputs(tmp_path)).mock.argv
    other = make_plan(make_spec(scenario_api=ANTHROPIC), make_inputs(tmp_path)).mock.argv
    assert not any(a.startswith("--api") for a in plain)
    assert f"--api={ANTHROPIC}" in other


def test_manifest_records_a_non_default_api() -> None:
    assert scenario_document(make_spec()) == {"id": "chat.basic", "version": 1}
    assert scenario_document(make_spec(scenario_api=ANTHROPIC)) == {
        "id": "chat.basic",
        "version": 1,
        "api": ANTHROPIC,
    }
    assert manifest_api({"id": "chat.basic", "version": 1}) == DEFAULT_API


# --- scoring ------------------------------------------------------------------------------


def _anthropic_repeat(attributes: dict[str, object]) -> list[Repeat]:
    run = manifest("chat.basic", 0, 1)
    run["scenario"]["api"] = ANTHROPIC
    traces = b.traces(b.span("chat mock-chat", attributes))
    return [Repeat.from_otlp(run, evidence_index(run, traces, b""), traces, b"")]


def _outcome(result: Doc, check_id: str) -> tuple[str, str | None]:
    check = next(c for c in result["checks"] if c["id"] == check_id)
    return check["capability"]["outcome"], check["conformance"] and check["conformance"]["outcome"]


@pytest.mark.parametrize(
    ("finish_reasons", "outcome"),
    [(["end_turn"], "pass"), (["stop"], "pass"), (["length"], "fail")],
)
def test_finish_reasons_accept_the_providers_value_and_its_equivalent(
    finish_reasons: list[str], outcome: str
) -> None:
    attributes: dict[str, object] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "anthropic",
        "gen_ai.request.model": "mock-chat",
        "gen_ai.response.id": "msg_canitrace_basic_1",
        "gen_ai.response.finish_reasons": finish_reasons,
        "gen_ai.usage.input_tokens": 23,
    }
    result = score(
        _anthropic_repeat(attributes), rubric=RUBRIC, scorer_version="0.0.0", scorer_commit=COMMIT
    )
    assert result["scenario"] == {"id": "chat.basic", "version": 1, "api": ANTHROPIC}
    assert _outcome(result, "call.finish_reasons") == (outcome, outcome)
    assert _outcome(result, "call.provider") == ("pass", "pass")
    assert _outcome(result, "call.response_id") == ("pass", "pass")
    validate(result)


def test_openai_provider_fails_an_anthropic_run() -> None:
    attributes: dict[str, object] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "openai",
        "gen_ai.request.model": "mock-chat",
    }
    result = score(
        _anthropic_repeat(attributes), rubric=RUBRIC, scorer_version="0.0.0", scorer_commit=COMMIT
    )
    assert _outcome(result, "call.provider") == ("fail", "fail")


def _bedrock_repeat(attributes: dict[str, object]) -> list[Repeat]:
    run = manifest("chat.basic", 0, 1)
    run["scenario"]["api"] = BEDROCK
    traces = b.traces(b.span("chat amazon.nova-micro-v1:0", attributes))
    return [Repeat.from_otlp(run, evidence_index(run, traces, b""), traces, b"")]


_BEDROCK_SPAN: dict[str, object] = {
    "gen_ai.operation.name": "chat",
    "gen_ai.provider.name": "aws.bedrock",
    "gen_ai.request.model": "amazon.nova-micro-v1:0",
    "gen_ai.response.finish_reasons": ["stop"],
}


def test_checks_on_unreported_values_are_scored_not_applicable_when_declared() -> None:
    declared = frozenset({"call.response_id", "call.response_model"})
    result = score(
        _bedrock_repeat(_BEDROCK_SPAN),
        rubric=RUBRIC,
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
        not_applicable=declared,
    )
    assert _outcome(result, "call.response_id") == ("not_applicable", "not_applicable")
    assert _outcome(result, "call.response_model") == ("not_applicable", "not_applicable")
    assert _outcome(result, "call.finish_reasons") == ("pass", "pass")
    assert _outcome(result, "span.name") == ("pass", "pass")


def test_scoring_refuses_unreported_values_not_declared_not_applicable() -> None:
    with pytest.raises(ScoringError, match=r"call\.response_id: the API does not report"):
        score(
            _bedrock_repeat(_BEDROCK_SPAN),
            rubric=RUBRIC,
            scorer_version="0.0.0",
            scorer_commit=COMMIT,
            not_applicable=frozenset({"call.response_model"}),
        )


def _gemini_repeat(name: str, attributes: dict[str, object]) -> list[Repeat]:
    run = manifest("chat.basic", 0, 1)
    run["scenario"]["api"] = GEMINI
    traces = b.traces(b.span(name, attributes))
    return [Repeat.from_otlp(run, evidence_index(run, traces, b""), traces, b"")]


_GEMINI_SPAN: dict[str, object] = {
    "gen_ai.operation.name": "generate_content",
    "gen_ai.provider.name": "gcp.gemini",
    "gen_ai.request.model": "gemini-3.5-flash-lite",
    "gen_ai.response.model": "gemini-3.5-flash-lite",
    "gen_ai.response.id": "canitrace-basic-1",
    "gen_ai.response.finish_reasons": ["STOP"],
}


def test_gemini_call_span_is_a_generate_content_span() -> None:
    result = score(
        _gemini_repeat("generate_content gemini-3.5-flash-lite", _GEMINI_SPAN),
        rubric=RUBRIC,
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
    )
    assert result["scenario"] == {"id": "chat.basic", "version": 1, "api": GEMINI}
    for check_id in ("span.name", "call.operation", "call.provider", "call.finish_reasons"):
        assert _outcome(result, check_id) == ("pass", "pass"), check_id
    validate(result)
    # A span that names another operation is not the call span: its attributes are found only
    # on a non-call span (ADR-0013).
    chat = {**_GEMINI_SPAN, "gen_ai.operation.name": "chat"}
    result = score(
        _gemini_repeat("chat gemini-3.5-flash-lite", chat),
        rubric=RUBRIC,
        scorer_version="0.0.0",
        scorer_commit=COMMIT,
    )
    assert _outcome(result, "call.provider") == ("fail", "fail")


# --- the site -----------------------------------------------------------------------------


def test_site_shows_the_apis_truth_and_its_equivalents() -> None:
    check = next(c for c in RUBRIC["checks"] if c["id"] == "call.finish_reasons")
    assert expected(check, ("chat.basic", 1)) == 'gen_ai.response.finish_reasons = ["stop"]'
    assert expected(check, ("chat.basic", 1), ANTHROPIC) == (
        'gen_ai.response.finish_reasons = ["end_turn"] or ["stop"]'
    )


def test_site_says_what_the_api_does_not_report() -> None:
    check = next(c for c in RUBRIC["checks"] if c["id"] == "call.response_model")
    assert expected(check, ("chat.basic", 1), BEDROCK) == (
        "nothing: the API does not report response_model"
    )
    name = next(c for c in RUBRIC["checks"] if c["id"] == "span.name")
    assert expected(name, ("chat.basic", 1), BEDROCK) == "name chat amazon.nova-micro-v1:0"
