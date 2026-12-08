"""One scenario, several provider APIs: documents, truth, wiring and scoring (ADR-0018)."""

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
)
from canitrace.runner.evidence import scenario_document
from canitrace.runner.plan import DUMMY_API_KEY, RESERVED_ENV, make_plan, subject_env
from canitrace.scoring import Repeat, score, true_values
from canitrace.site.pages import expected
from tests import otlp_build as b
from tests.runner_helpers import make_inputs, make_spec
from tests.test_scoring import COMMIT, RUBRIC, evidence_index, manifest

Doc = dict[str, Any]
ANTHROPIC = "anthropic.messages"

# --- documents ----------------------------------------------------------------------------


def test_every_scenario_has_a_document_for_each_api() -> None:
    for scenario_id, version in scenario_versions().items():
        assert scenario_apis(scenario_id, version) == [ANTHROPIC, DEFAULT_API]
        for api in (ANTHROPIC, DEFAULT_API):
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


# --- the site -----------------------------------------------------------------------------


def test_site_shows_the_apis_truth_and_its_equivalents() -> None:
    check = next(c for c in RUBRIC["checks"] if c["id"] == "call.finish_reasons")
    assert expected(check, ("chat.basic", 1)) == 'gen_ai.response.finish_reasons = ["stop"]'
    assert expected(check, ("chat.basic", 1), ANTHROPIC) == (
        'gen_ai.response.finish_reasons = ["end_turn"] or ["stop"]'
    )
