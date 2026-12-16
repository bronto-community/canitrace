"""Fidelity of the mock's tool turns, for every API it speaks (ADR-0033).

A: each provider's SDK parses the tool calls, sends the results back as its documentation shows,
   and the mock accepts every call of the script. Where the SDK runs tools itself (google-genai's
   automatic function calling, the Anthropic SDK's tool runner), it runs agent.loop on its own.
B: every tool-turn reply validates against the same published description as the plain replies
   (OpenAI's and Microsoft's schemas, Anthropic's documented examples, the Bedrock service
   model, the Gemini discovery document).
C: recordings of a real tool round trip per API are left to a maintainer (ADR-0033, step 4).
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
# boto3 ships no type information, and google-genai types contents with a type pyright cannot
# resolve fully; the fidelity helpers of the per-API test modules are reused as they are.

import json
from pathlib import Path
from typing import Any, cast

import anthropic
import openai
import pytest
from google.genai import types
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam

from canitrace.mock import (
    anthropic_messages,
    azure_openai_chat,
    bedrock_converse,
    gemini_generate_content,
    openai_chat,
)
from tests import test_mock_fidelity as openai_fidelity
from tests import test_mock_fidelity_anthropic as anthropic_fidelity
from tests import test_mock_fidelity_azure_openai as azure_fidelity
from tests import test_mock_fidelity_bedrock as bedrock_fidelity
from tests import test_mock_fidelity_gemini as gemini_fidelity
from tests import test_mock_tools as mock_tools
from tests.mock_helpers import journal, running, scenario

Doc = dict[str, Any]

QUESTION = "What is the weather in Paris, and what time is it there?"
CITY: dict[str, object] = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
}
DESCRIPTIONS = {"get_weather": "The weather in a city.", "get_time": "The local time in a city."}
SCENARIOS = ("tool.call", "agent.loop")


def get_weather(city: str) -> str:
    """The weather in a city."""
    return f"Sunny in {city}."


def get_time(city: str) -> str:
    """The local time in a city."""
    return f"12:00 in {city}."


TOOLS = {"get_weather": get_weather, "get_time": get_time}


def _truth(scenario_id: str, api: str) -> Doc:
    return scenario(scenario_id, api)["truth"]


def _all_expected(path: Path, truth: Doc) -> None:
    """The mock journaled every call of the script as expected, each with the results of all
    earlier tool calls and every declared tool."""
    entries = journal(path)
    assert [e["violation"] for e in entries] == [None] * truth["calls"]
    answered = [0]
    for turn in truth["turns"][:-1]:
        answered.append(answered[-1] + len(turn["tool_calls"]))
    assert [e["request"]["tool_results"] for e in entries] == answered
    assert all(e["request"]["tools"] == sorted(truth["tools"]) for e in entries)


# --- A: OpenAI and Azure OpenAI -----------------------------------------------------------


def _openai_tools(names: list[str]) -> list[ChatCompletionToolParam]:
    return [
        {
            "type": "function",
            "function": {"name": n, "description": DESCRIPTIONS[n], "parameters": CITY},
        }
        for n in names
    ]


def _openai_loop(client: openai.OpenAI, model: str, truth: Doc) -> None:
    """The loop of OpenAI's function calling guide: append the assistant message, then one
    ``tool`` message per call, until the model answers."""
    messages: list[ChatCompletionMessageParam] = [{"role": "user", "content": QUESTION}]
    tools = _openai_tools(truth["tools"])
    for turn in truth["turns"]:
        completion = client.chat.completions.create(model=model, messages=messages, tools=tools)
        (choice,) = completion.choices
        assert completion.id == turn["response_id"]
        assert completion.model == truth["response_model"]
        assert choice.finish_reason == turn["finish_reasons"][0]
        assert completion.usage is not None
        assert completion.usage.prompt_tokens == turn["input_tokens"]
        assert completion.usage.completion_tokens == turn["output_tokens"]
        calls = [c for c in choice.message.tool_calls or [] if c.type == "function"]
        expected = [(c["id"], c["name"], c["arguments"]) for c in turn.get("tool_calls", [])]
        assert [(c.id, c.function.name, json.loads(c.function.arguments)) for c in calls] == (
            expected
        )
        if not calls:
            assert choice.message.content == openai_chat.CONTENT
            return
        messages.append(cast(ChatCompletionMessageParam, choice.message.model_dump()))
        for call in calls:
            result = TOOLS[call.function.name](**json.loads(call.function.arguments))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    pytest.fail("the model never answered")


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_openai_sdk_runs_the_tool_loop(scenario_id: str, tmp_path: Path) -> None:
    truth = _truth(scenario_id, openai_chat.API)
    path = tmp_path / "journal.jsonl"
    with running(scenario_id, path) as server:
        _openai_loop(openai_fidelity._client(server.url), "mock-chat", truth)
    _all_expected(path, truth)


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_azure_openai_sdk_runs_the_tool_loop(scenario_id: str, tmp_path: Path) -> None:
    api = azure_openai_chat.API
    truth = _truth(scenario_id, api)
    path = tmp_path / "journal.jsonl"
    with running(scenario_id, path, api) as server:
        _openai_loop(azure_fidelity._client(server.url), "gpt-5-mini", truth)
    _all_expected(path, truth)


# --- A: Anthropic -------------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_anthropic_sdk_runs_the_tool_loop(scenario_id: str, tmp_path: Path) -> None:
    """The loop of Anthropic's "Handle tool calls": the reply's content unchanged as an
    assistant message, then a user message with one tool_result per tool_use block, with the
    same tools as the first request."""
    api = anthropic_messages.API
    truth = _truth(scenario_id, api)
    path = tmp_path / "journal.jsonl"
    tools: list[anthropic.types.ToolParam] = [
        {"name": n, "description": DESCRIPTIONS[n], "input_schema": CITY} for n in truth["tools"]
    ]
    messages: list[anthropic.types.MessageParam] = [{"role": "user", "content": QUESTION}]
    with running(scenario_id, path, api) as server:
        client = anthropic_fidelity._client(server.url)
        for turn in truth["turns"]:
            message = client.messages.create(
                model="mock-chat", max_tokens=64, messages=messages, tools=tools
            )
            assert (message.id, message.stop_reason) == (
                turn["response_id"],
                turn["finish_reasons"][0],
            )
            assert (message.usage.input_tokens, message.usage.output_tokens) == (
                turn["input_tokens"],
                turn["output_tokens"],
            )
            uses = [b for b in message.content if b.type == "tool_use"]
            expected = [(c["id"], c["name"], c["arguments"]) for c in turn.get("tool_calls", [])]
            assert [(b.id, b.name, b.input) for b in uses] == expected
            if not uses:
                break
            messages.append({"role": "assistant", "content": message.content})
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": b.id,
                            "content": TOOLS[b.name](**cast(dict[str, str], b.input)),
                        }
                        for b in uses
                    ],
                }
            )
    _all_expected(path, truth)


@pytest.mark.parametrize("threaded", [True, False], ids=["thread", "no-thread"])
def test_anthropic_tool_runner_runs_the_agent_loop(threaded: bool, tmp_path: Path) -> None:
    """The SDK's tool runner (``client.beta``) runs the tools and calls the model until it
    answers: the way anthropic-python's driver runs agent.loop (ADR-0033).

    By default it keeps the conversation in a beta thread: the first request creates one, the
    next continue it and send only the new turn's messages, without tools. With
    ``thread=False`` it sends the whole history and the tools every time."""
    api = anthropic_messages.API
    truth = _truth("agent.loop", api)
    path = tmp_path / "journal.jsonl"
    ran: list[str] = []

    @anthropic.beta_tool
    def get_weather(city: str) -> str:
        """The weather in a city.

        Args:
            city: The city.
        """
        ran.append("get_weather")
        return f"Sunny in {city}."

    @anthropic.beta_tool
    def get_time(city: str) -> str:
        """The local time in a city.

        Args:
            city: The city.
        """
        ran.append("get_time")
        return f"12:00 in {city}."

    with running("agent.loop", path, api) as server:
        messages = anthropic_fidelity._client(server.url).beta.messages
        runner = (
            messages.tool_runner(
                model="mock-chat",
                max_tokens=64,
                messages=[{"role": "user", "content": QUESTION}],
                tools=[get_time, get_weather],
            )
            if threaded
            else messages.tool_runner(
                model="mock-chat",
                max_tokens=64,
                messages=[{"role": "user", "content": QUESTION}],
                tools=[get_time, get_weather],
                thread=False,
            )
        )
        final = runner.until_done()
    assert ran == ["get_weather", "get_time"]
    assert final.id == truth["turns"][-1]["response_id"]
    if not threaded:
        _all_expected(path, truth)
        return
    entries = journal(path)
    assert [e["violation"] for e in entries] == [None, None, None]
    assert [e["request"]["thread"] for e in entries] == ["create", "continue", "continue"]
    assert [e["request"]["tools"] for e in entries] == [sorted(truth["tools"]), [], []]
    assert [e["request"]["tool_results"] for e in entries] == [0, 1, 1]


# --- A: Bedrock Converse ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_boto3_runs_the_tool_loop(scenario_id: str, tmp_path: Path) -> None:
    """The loop of Bedrock's tool use guide: the output message as is, then a user message with
    one toolResult per toolUse, with the same toolConfig."""
    api = bedrock_converse.API
    truth = _truth(scenario_id, api)
    config = {
        "tools": [
            {
                "toolSpec": {
                    "name": n,
                    "description": DESCRIPTIONS[n],
                    "inputSchema": {"json": CITY},
                }
            }
            for n in truth["tools"]
        ]
    }
    messages: list[Doc] = [{"role": "user", "content": [{"text": QUESTION}]}]
    with bedrock_fidelity._client(scenario_id, tmp_path) as client:
        for turn in truth["turns"]:
            response = client.converse(
                modelId=bedrock_fidelity.MODEL, messages=messages, toolConfig=config
            )
            assert response["stopReason"] == turn["finish_reasons"][0]
            usage = response["usage"]
            assert (usage["inputTokens"], usage["outputTokens"]) == (
                turn["input_tokens"],
                turn["output_tokens"],
            )
            output = response["output"]["message"]
            uses = [b["toolUse"] for b in output["content"] if "toolUse" in b]
            expected = [(c["id"], c["name"], c["arguments"]) for c in turn.get("tool_calls", [])]
            assert [(u["toolUseId"], u["name"], u["input"]) for u in uses] == expected
            if not uses:
                break
            messages.append(output)
            results = [
                {
                    "toolResult": {
                        "toolUseId": u["toolUseId"],
                        "content": [{"text": TOOLS[u["name"]](**u["input"])}],
                        "status": "success",
                    }
                }
                for u in uses
            ]
            messages.append({"role": "user", "content": results})
    _all_expected(tmp_path / "journal.jsonl", truth)


# --- A: Gemini ----------------------------------------------------------------------------


def _declarations(names: list[str]) -> list[types.Tool]:
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=n, description=DESCRIPTIONS[n], parameters_json_schema=CITY
                )
                for n in names
            ]
        )
    ]


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_google_genai_runs_the_tool_loop(scenario_id: str, tmp_path: Path) -> None:
    """The manual loop of Gemini function calling: the model's content as is, then a user
    content with one function response per call, naming the call's function and id."""
    api = gemini_generate_content.API
    truth = _truth(scenario_id, api)
    config = types.GenerateContentConfig(
        tools=_declarations(truth["tools"]),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=QUESTION)])
    ]
    with gemini_fidelity._client(scenario_id, tmp_path) as client:
        for turn in truth["turns"]:
            response = client.models.generate_content(
                model=gemini_fidelity.MODEL, contents=contents, config=config
            )
            assert response.response_id == turn["response_id"]
            candidate = (response.candidates or [])[0]
            assert candidate.finish_reason == turn["finish_reasons"][0]
            assert response.usage_metadata is not None
            assert response.usage_metadata.prompt_token_count == turn["input_tokens"]
            assert response.usage_metadata.candidates_token_count == turn["output_tokens"]
            calls = response.function_calls or []
            expected = [(c["id"], c["name"], c["arguments"]) for c in turn.get("tool_calls", [])]
            assert [(c.id, c.name, c.args) for c in calls] == expected
            if not calls:
                assert response.text == gemini_generate_content.CONTENT
                break
            assert candidate.content is not None
            contents.append(candidate.content)
            parts = [
                types.Part.from_function_response(
                    name=c.name or "",
                    response={"result": TOOLS[c.name or ""](**(c.args or {}))},
                    id=c.id,
                )
                for c in calls
            ]
            contents.append(types.Content(role="user", parts=parts))
    _all_expected(tmp_path / "journal.jsonl", truth)


def test_google_genai_automatic_function_calling_runs_the_agent_loop(tmp_path: Path) -> None:
    """google-genai runs Python functions passed as tools itself (automatic function calling,
    on by default): the way gemini-python's driver runs agent.loop (ADR-0033)."""
    api = gemini_generate_content.API
    truth = _truth("agent.loop", api)
    with gemini_fidelity._client("agent.loop", tmp_path) as client:
        response = client.models.generate_content(
            model=gemini_fidelity.MODEL,
            contents=QUESTION,
            config=types.GenerateContentConfig(tools=[get_weather, get_time]),
        )
    assert response.text == gemini_generate_content.CONTENT
    assert response.response_id == truth["turns"][-1]["response_id"]
    history = response.automatic_function_calling_history or []
    responses = [
        (p.function_response.id, p.function_response.name)
        for content in history
        for p in content.parts or []
        if p.function_response is not None
    ]
    assert responses == [("call_canitrace_1", "get_weather"), ("call_canitrace_2", "get_time")]
    _all_expected(tmp_path / "journal.jsonl", truth)


# --- B: the published descriptions --------------------------------------------------------


def _replies(api: str, scenario_id: str) -> list[Doc]:
    """Every reply of the script, each to a request that declares the tools and answers all
    earlier tool calls (the requests of tests/test_mock_tools.py), as parsed JSON."""
    (adapter,) = [a for a in mock_tools.APIS if a.name == api]
    document = scenario(scenario_id, api)
    body = adapter.body(document["truth"]["tools"])
    replies: list[Doc] = []
    for call in range(1, document["truth"]["calls"] + 1):
        reply, entry, served = mock_tools._ask(adapter, document, body, call)
        assert (reply.status, entry["violation"]) == (200, None)
        replies.append(served)
        adapter.add_turn(body, adapter.calls(served))
    return replies


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_openai_tool_replies_match_the_published_schema(scenario_id: str) -> None:
    validator = openai_fidelity._validator("CreateChatCompletionResponse")
    for reply in _replies(openai_chat.API, scenario_id):
        assert [e.message for e in validator.iter_errors(reply)] == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_azure_tool_replies_match_the_published_schema(scenario_id: str) -> None:
    for reply in _replies(azure_openai_chat.API, scenario_id):
        assert azure_fidelity._check(200, reply) == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_anthropic_tool_replies_have_the_documented_structure(scenario_id: str) -> None:
    message = anthropic_fidelity._documented("message.json")
    example = anthropic_fidelity._documented("tool-use.json")
    (tool_use,) = [b for b in example["content"] if b["type"] == "tool_use"]
    omit = anthropic_fidelity.OMITTED_WHEN_NULL
    for served in _replies(anthropic_messages.API, scenario_id):
        if served["stop_reason"] != "tool_use":
            assert anthropic_fidelity._same_structure(served, message, may_omit=omit) == []
            continue
        blocks = served["content"]
        envelope = {**served, "content": message["content"]}
        assert anthropic_fidelity._same_structure(envelope, message, may_omit=omit) == []
        # input is the tool's own object, whatever its schema; the rest is the example's.
        assert all(isinstance(b["input"], dict) for b in blocks)
        shapes = [{**b, "input": {}} for b in blocks]
        assert anthropic_fidelity._same_structure(shapes, [{**tool_use, "input": {}}]) == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_bedrock_tool_replies_have_the_modelled_shape(scenario_id: str) -> None:
    output = bedrock_fidelity.CONVERSE["output"]["shape"]
    for reply in _replies(bedrock_converse.API, scenario_id):
        assert bedrock_fidelity.shape_problems(reply, output) == []


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_gemini_tool_replies_have_the_described_shape(scenario_id: str) -> None:
    schema = gemini_fidelity.SCHEMAS["GenerateContentResponse"]
    for reply in _replies(gemini_generate_content.API, scenario_id):
        assert gemini_fidelity.shape_problems(reply, schema) == []
