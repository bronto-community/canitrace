"""Scenarios with several model calls: tool.call/1 and agent.loop/1 (ADR-0033)."""

import copy
import re
from typing import Any

import pytest

from canitrace.documents import DocumentError, validate
from canitrace.rubric import load_scenario, scenario_apis, unreported_keys
from canitrace.scoring import true_values

Doc = dict[str, Any]

OPENAI = "openai.chat_completions"
RESPONSES = "openai.responses"
AZURE = "azure.ai.openai.chat_completions"
ANTHROPIC = "anthropic.messages"
BEDROCK = "aws.bedrock.converse"
GEMINI = "gcp.gemini.generate_content"
APIS = [ANTHROPIC, BEDROCK, AZURE, GEMINI, OPENAI, RESPONSES]
SCENARIOS = ("tool.call", "agent.loop")

# ADR-0033, section 2: the truth of a tool turn is the provider's value, with the conventions'.
TOOL_TURN_REASONS = {
    OPENAI: [["tool_calls"], ["tool_call"]],
    AZURE: [["tool_calls"], ["tool_call"]],
    ANTHROPIC: [["tool_use"], ["tool_call"]],
    BEDROCK: [["tool_use"], ["tool_call"]],
    GEMINI: [["STOP"], ["stop"], ["tool_call"]],
    # The Responses API reports a status, not a finish reason; instrumentations derive the
    # conventions' value from the output items.
    RESPONSES: [["completed"], ["tool_call"]],
}
ID_PREFIX = {
    OPENAI: "call_canitrace_",
    AZURE: "call_canitrace_",
    ANTHROPIC: "toolu_canitrace_",
    BEDROCK: "tooluse_canitrace_",
    GEMINI: "call_canitrace_",
    RESPONSES: "call_canitrace_",
}


def _truth(scenario_id: str, api: str) -> Doc:
    return load_scenario(scenario_id, 1, api)["truth"]


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_every_api_has_a_document(scenario_id: str) -> None:
    assert scenario_apis(scenario_id, 1) == APIS


@pytest.mark.parametrize("api", APIS)
def test_tool_call_is_one_round_trip(api: str) -> None:
    truth = _truth("tool.call", api)
    assert truth["calls"] == len(truth["turns"]) == 2
    assert truth["tools"] == ["get_weather"]
    assert "agent_name" not in truth
    first, last = truth["turns"]
    assert [c["name"] for c in first["tool_calls"]] == ["get_weather"]
    assert "tool_calls" not in last


@pytest.mark.parametrize("api", APIS)
def test_agent_loop_asks_for_each_tool_then_answers(api: str) -> None:
    truth = _truth("agent.loop", api)
    assert truth["agent_name"] == "weather_agent"
    assert truth["tools"] == ["get_time", "get_weather"]
    assert truth["calls"] == len(truth["turns"]) == 3
    names = [[c["name"] for c in t.get("tool_calls", [])] for t in truth["turns"]]
    assert names == [["get_weather"], ["get_time"], []]


@pytest.mark.parametrize("api", APIS)
@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_turns_follow_the_provider_and_the_conventions(scenario_id: str, api: str) -> None:
    truth = _truth(scenario_id, api)
    plain = load_scenario("chat.basic", 1, api)["truth"]
    for key in ("operation", "provider", "request_model"):
        assert truth[key] == plain[key]
    assert truth.get("response_model") == plain.get("response_model")
    assert unreported_keys(truth) == unreported_keys(plain)
    *tool_turns, answer = truth["turns"]
    for turn in tool_turns:
        assert true_values(turn, "finish_reasons") == TOOL_TURN_REASONS[api]
    # The answer ends as chat.basic does.
    assert true_values(answer, "finish_reasons") == true_values(plain, "finish_reasons")
    ids = [c["id"] for t in tool_turns for c in t["tool_calls"]]
    assert ids == [f"{ID_PREFIX[api]}{n}" for n in range(1, len(ids) + 1)]
    # Bedrock's toolUseId pattern and length (botocore's service model), which every id keeps.
    assert all(re.fullmatch(r"[a-zA-Z0-9_.:-]{1,64}", i) for i in ids)
    for key in ("input_tokens", "output_tokens"):
        assert truth[key] == sum(t[key] for t in truth["turns"])
    responses = [t.get("response_id") for t in truth["turns"]]
    if "response_id" in unreported_keys(truth):
        assert responses == [None] * len(responses)
    else:
        assert len(set(responses)) == len(responses)


def test_token_counts_are_the_same_for_every_api() -> None:
    for scenario_id in SCENARIOS:
        counts = {
            api: [
                (t["input_tokens"], t["output_tokens"]) for t in _truth(scenario_id, api)["turns"]
            ]
            for api in APIS
        }
        assert len({tuple(c) for c in counts.values()}) == 1


# --- rules checked in code ----------------------------------------------------------------


def _document() -> Doc:
    return copy.deepcopy(load_scenario("agent.loop", 1))


def _problems(document: Doc) -> str:
    with pytest.raises(DocumentError) as raised:
        validate(document)
    return str(raised.value)


def test_the_packaged_document_is_valid() -> None:
    assert validate(_document()) == "scenario"


def test_calls_is_the_number_of_turns() -> None:
    document = _document()
    document["truth"]["calls"] = 2
    assert "but there are 3 turns" in _problems(document)


@pytest.mark.parametrize("key", ["input_tokens", "output_tokens"])
def test_token_counts_are_the_totals_over_the_turns(key: str) -> None:
    document = _document()
    document["truth"][key] += 1
    assert f"/truth/{key} must be the total over the turns" in _problems(document)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("response_id", "x"),
        ("finish_reasons", ["stop"]),
        ("equivalents", {"finish_reasons": [["stop"]]}),
        ("cache_read_input_tokens", 1),
        ("error", True),
    ],
)
def test_per_call_keys_move_into_the_turns(key: str, value: object) -> None:
    document = _document()
    document["truth"][key] = value
    assert "are given per turn" in _problems(document)


def test_tool_calls_name_declared_tools() -> None:
    document = _document()
    document["truth"]["tools"] = ["get_weather"]
    assert "does not declare ['get_time']" in _problems(document)


def test_tools_are_unique() -> None:
    document = _document()
    document["truth"]["tools"] = ["get_time", "get_time", "get_weather"]
    assert "tools must be unique" in _problems(document)


def test_tool_call_ids_are_unique() -> None:
    document = _document()
    document["truth"]["turns"][1]["tool_calls"][0]["id"] = "call_canitrace_1"
    assert "ids must be unique" in _problems(document)


def test_the_last_turn_calls_no_tool() -> None:
    document = _document()
    document["truth"]["turns"][2]["tool_calls"] = [
        {"id": "call_canitrace_3", "name": "get_time", "arguments": {}}
    ]
    assert "the last turn answers" in _problems(document)


def test_a_reported_response_id_is_in_every_turn() -> None:
    document = _document()
    del document["truth"]["turns"][1]["response_id"]
    assert "/truth/turns/1: response_id is reported" in _problems(document)


def test_an_unreported_response_id_is_in_no_turn() -> None:
    document = copy.deepcopy(load_scenario("agent.loop", 1, BEDROCK))
    document["truth"]["turns"][0]["response_id"] = "x"
    assert "/truth/turns/0: response_id is unreported" in _problems(document)


def test_tool_calls_without_ids_make_the_id_unreported() -> None:
    # The outcome ADR-0033 allows for Gemini if the real API sends no FunctionCall.id.
    document = copy.deepcopy(load_scenario("agent.loop", 1, GEMINI))
    for turn in document["truth"]["turns"]:
        for call in turn.get("tool_calls", []):
            del call["id"]
    assert "tool_call_id exactly when no tool call has an id" in _problems(document)
    document["truth"]["unreported"] = ["tool_call_id"]
    assert validate(document) == "scenario"


def test_ids_are_given_for_every_tool_call_or_none() -> None:
    document = _document()
    del document["truth"]["turns"][0]["tool_calls"][0]["id"]
    assert "either every tool call has an id or none has" in _problems(document)


def test_an_unreported_tool_call_id_needs_tool_calls() -> None:
    document = copy.deepcopy(load_scenario("chat.basic", 1))
    document["truth"]["unreported"] = ["tool_call_id"]
    assert "tool_call_id needs turns with tool calls" in _problems(document)


@pytest.mark.parametrize(
    "arguments",
    [{"city": 1.5}, {"city": {"nested": "x"}}, {"bad name": "x"}],
)
def test_arguments_are_flat_and_without_floats(arguments: Doc) -> None:
    document = _document()
    document["truth"]["turns"][0]["tool_calls"][0]["arguments"] = arguments
    with pytest.raises((DocumentError, TypeError)):
        validate(document)
