"""Tool turns in the mock's pure cores, for every API it speaks (ADR-0033).

Each API answers a tool turn in its own shape, reads the tools a request declares and the tool
results it sends back in its own shape, and applies the same two rules: ``tools_missing`` and
``tool_result_missing``. The journal records tool names and the number of matching results,
never arguments or results.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import pytest

from canitrace.mock import (
    anthropic_messages,
    azure_openai_chat,
    bedrock_converse,
    gemini_generate_content,
    openai_chat,
    openai_responses,
)
from canitrace.mock.openai_chat import Reply, Request
from canitrace.rubric import load_scenario

Doc = dict[str, Any]
Call = tuple[str | None, str, Doc]
"""A tool call as a reply carries it: id, name, arguments."""

CANARY = "canitrace-tool-content-must-never-be-journaled"
QUESTION = "What is the weather in Paris?"


@dataclass(frozen=True)
class Api:
    """How one API asks, answers and carries tool results, for these tests."""

    name: str
    path: str
    respond: Callable[[Doc, Request], tuple[Reply, Doc]]
    body: Callable[[list[str]], Doc]
    """A first request declaring the given tools."""
    add_turn: Callable[[Doc, list[Call]], None]
    """Append the model's tool calls and the application's results for them."""
    calls: Callable[[Doc], list[Call]]
    finish: Callable[[Doc], str]
    usage: Callable[[Doc], tuple[int, int]]
    response_id: Callable[[Doc], str | None]
    has_text: Callable[[Doc], bool]


def _schema() -> Doc:
    return {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}


# --- OpenAI and Azure OpenAI ---------------------------------------------------------------


def _openai_body(model: str) -> Callable[[list[str]], Doc]:
    def body(tools: list[str]) -> Doc:
        return {
            "model": model,
            "messages": [{"role": "user", "content": QUESTION}],
            "tools": [
                {"type": "function", "function": {"name": n, "parameters": _schema()}}
                for n in tools
            ],
        }

    return body


def _openai_add_turn(body: Doc, calls: list[Call]) -> None:
    tool_calls = [
        {
            "id": i,
            "type": "function",
            "function": {"name": n, "arguments": json.dumps({**a, "note": CANARY})},
        }
        for i, n, a in calls
    ]
    body["messages"].append({"role": "assistant", "content": None, "tool_calls": tool_calls})
    for i, _, _ in calls:
        body["messages"].append({"role": "tool", "tool_call_id": i, "content": CANARY})


def _openai_calls(reply: Doc) -> list[Call]:
    calls = cast(list[Doc], reply["choices"][0]["message"].get("tool_calls") or [])
    return [(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls]


def _openai_api(name: str, path: str, model: str, respond: Any) -> Api:
    return Api(
        name=name,
        path=path,
        respond=respond,
        body=_openai_body(model),
        add_turn=_openai_add_turn,
        calls=_openai_calls,
        finish=lambda r: r["choices"][0]["finish_reason"],
        usage=lambda r: (r["usage"]["prompt_tokens"], r["usage"]["completion_tokens"]),
        response_id=lambda r: r["id"],
        has_text=lambda r: r["choices"][0]["message"]["content"] is not None,
    )


# --- Anthropic ----------------------------------------------------------------------------


def _anthropic_body(tools: list[str]) -> Doc:
    return {
        "model": "mock-chat",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": QUESTION}],
        "tools": [{"name": n, "input_schema": _schema()} for n in tools],
    }


def _anthropic_add_turn(body: Doc, calls: list[Call]) -> None:
    uses = [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in calls]
    results = [{"type": "tool_result", "tool_use_id": i, "content": CANARY} for i, _, _ in calls]
    body["messages"] += [
        {"role": "assistant", "content": uses},
        {"role": "user", "content": results},
    ]


ANTHROPIC = Api(
    name=anthropic_messages.API,
    path="/v1/messages",
    respond=anthropic_messages.respond,
    body=_anthropic_body,
    add_turn=_anthropic_add_turn,
    calls=lambda r: [
        (b["id"], b["name"], b["input"]) for b in r["content"] if b["type"] == "tool_use"
    ],
    finish=lambda r: r["stop_reason"],
    usage=lambda r: (r["usage"]["input_tokens"], r["usage"]["output_tokens"]),
    response_id=lambda r: r["id"],
    has_text=lambda r: any(b["type"] == "text" for b in r["content"]),
)


# --- Bedrock Converse ---------------------------------------------------------------------


def _bedrock_body(tools: list[str]) -> Doc:
    specs = [{"toolSpec": {"name": n, "inputSchema": {"json": _schema()}}} for n in tools]
    body: Doc = {"messages": [{"role": "user", "content": [{"text": QUESTION}]}]}
    if specs:
        body["toolConfig"] = {"tools": specs}
    return body


def _bedrock_add_turn(body: Doc, calls: list[Call]) -> None:
    uses = [{"toolUse": {"toolUseId": i, "name": n, "input": a}} for i, n, a in calls]
    results = [
        {"toolResult": {"toolUseId": i, "content": [{"text": CANARY}], "status": "success"}}
        for i, _, _ in calls
    ]
    body["messages"] += [
        {"role": "assistant", "content": uses},
        {"role": "user", "content": results},
    ]


BEDROCK = Api(
    name=bedrock_converse.API,
    path="/model/amazon.nova-micro-v1%3A0/converse",
    respond=bedrock_converse.respond,
    body=_bedrock_body,
    add_turn=_bedrock_add_turn,
    calls=lambda r: [
        (b["toolUse"]["toolUseId"], b["toolUse"]["name"], b["toolUse"]["input"])
        for b in r["output"]["message"]["content"]
        if "toolUse" in b
    ],
    finish=lambda r: r["stopReason"],
    usage=lambda r: (r["usage"]["inputTokens"], r["usage"]["outputTokens"]),
    response_id=lambda r: None,
    has_text=lambda r: any("text" in b for b in r["output"]["message"]["content"]),
)


# --- Gemini -------------------------------------------------------------------------------


def _gemini_body(tools: list[str]) -> Doc:
    body: Doc = {"contents": [{"role": "user", "parts": [{"text": QUESTION}]}]}
    if tools:
        body["tools"] = [
            {"functionDeclarations": [{"name": n, "parameters": _schema()} for n in tools]}
        ]
    return body


def _gemini_add_turn(body: Doc, calls: list[Call]) -> None:
    asked = [{"functionCall": {"id": i, "name": n, "args": a}} for i, n, a in calls]
    answered = [
        {"functionResponse": {"id": i, "name": n, "response": {"result": CANARY}}}
        for i, n, _ in calls
    ]
    body["contents"] += [{"role": "model", "parts": asked}, {"role": "user", "parts": answered}]


GEMINI = Api(
    name=gemini_generate_content.API,
    path="/v1/models/gemini-3.5-flash-lite:generateContent",
    respond=gemini_generate_content.respond,
    body=_gemini_body,
    add_turn=_gemini_add_turn,
    calls=lambda r: [
        (p["functionCall"].get("id"), p["functionCall"]["name"], p["functionCall"]["args"])
        for p in r["candidates"][0]["content"]["parts"]
        if "functionCall" in p
    ],
    finish=lambda r: r["candidates"][0]["finishReason"],
    usage=lambda r: (
        r["usageMetadata"]["promptTokenCount"],
        r["usageMetadata"]["candidatesTokenCount"],
    ),
    response_id=lambda r: r["responseId"],
    has_text=lambda r: any("text" in p for p in r["candidates"][0]["content"]["parts"]),
)

# --- OpenAI Responses ---------------------------------------------------------------------


def _responses_body(tools: list[str]) -> Doc:
    return {
        "model": "mock-chat",
        "input": [{"role": "user", "content": QUESTION}],
        "tools": [{"type": "function", "name": n, "parameters": _schema()} for n in tools],
    }


def _responses_add_turn(body: Doc, calls: list[Call]) -> None:
    for i, n, a in calls:
        arguments = json.dumps({**a, "note": CANARY})
        body["input"].append(
            {"type": "function_call", "call_id": i, "name": n, "arguments": arguments}
        )
    for i, _, _ in calls:
        body["input"].append({"type": "function_call_output", "call_id": i, "output": CANARY})


def _responses_calls(reply: Doc) -> list[Call]:
    items = [i for i in cast(list[Doc], reply["output"]) if i["type"] == "function_call"]
    return [(i["call_id"], i["name"], json.loads(i["arguments"])) for i in items]


RESPONSES = Api(
    name=openai_responses.API,
    path="/v1/responses",
    respond=openai_responses.respond,
    body=_responses_body,
    add_turn=_responses_add_turn,
    calls=_responses_calls,
    finish=lambda r: r["status"],
    usage=lambda r: (r["usage"]["input_tokens"], r["usage"]["output_tokens"]),
    response_id=lambda r: r["id"],
    has_text=lambda r: any(i["type"] == "message" for i in r["output"]),
)

APIS = [
    _openai_api(openai_chat.API, "/v1/chat/completions", "mock-chat", openai_chat.respond),
    _openai_api(
        azure_openai_chat.API,
        "/openai/v1/chat/completions",
        "gpt-5-mini",
        azure_openai_chat.respond,
    ),
    ANTHROPIC,
    BEDROCK,
    GEMINI,
    RESPONSES,
]
SCENARIOS = ("tool.call", "agent.loop")


def _scenario(scenario_id: str, api: Api) -> Doc:
    return load_scenario(scenario_id, 1, api.name)


def _request(api: Api, body: Doc, call: int) -> Request:
    headers = [("content-type", "application/json")]
    return Request(call, "POST", api.path, headers, json.dumps(body).encode(), call)


def _ask(api: Api, scenario: Doc, body: Doc, call: int) -> tuple[Reply, Doc, Doc]:
    reply, entry = api.respond(scenario, _request(api, body, call))
    return reply, entry, cast(Doc, json.loads(reply.body))


def _truth_calls(turn: Doc) -> list[Call]:
    return [(c.get("id"), c["name"], c["arguments"]) for c in turn.get("tool_calls", [])]


def _params() -> list[Any]:
    return [
        pytest.param(api, scenario_id, id=f"{scenario_id}-{api.name}")
        for api in APIS
        for scenario_id in SCENARIOS
    ]


# --- the round trip -----------------------------------------------------------------------


@pytest.mark.parametrize(("api", "scenario_id"), _params())
def test_the_script_runs_turn_by_turn(api: Api, scenario_id: str) -> None:
    scenario = _scenario(scenario_id, api)
    truth = scenario["truth"]
    body = api.body(truth["tools"])
    answered = 0
    for call, turn in enumerate(truth["turns"], 1):
        reply, entry, served = _ask(api, scenario, body, call)
        assert (reply.status, entry["violation"], entry["expected"]) == (200, None, True)
        assert entry["request"]["tools"] == sorted(truth["tools"])
        assert entry["request"]["tool_results"] == answered
        assert api.calls(served) == _truth_calls(turn)
        assert api.finish(served) == turn["finish_reasons"][0]
        assert api.usage(served) == (turn["input_tokens"], turn["output_tokens"])
        assert api.response_id(served) == turn.get("response_id")
        # A tool turn carries the tool calls and no text; the answer is text.
        assert api.has_text(served) is ("tool_calls" not in turn)
        api.add_turn(body, api.calls(served))
        answered += len(api.calls(served))
    reply, entry, _ = _ask(api, scenario, body, truth["calls"] + 1)
    assert (reply.status, entry["violation"]) == (400, "too_many_requests")


@pytest.mark.parametrize(("api", "scenario_id"), _params())
def test_a_missing_tool_is_a_violation(api: Api, scenario_id: str) -> None:
    scenario = _scenario(scenario_id, api)
    tools = cast(list[str], scenario["truth"]["tools"])
    declarations: list[list[str]] = [[], tools[1:]]
    for declared in declarations:
        reply, entry, _ = _ask(api, scenario, api.body(declared), 1)
        assert (reply.status, entry["violation"], entry["expected"]) == (
            400,
            "tools_missing",
            False,
        )
        assert entry["request"]["tools"] == sorted(declared)


@pytest.mark.parametrize(("api", "scenario_id"), _params())
def test_a_missing_tool_result_is_a_violation(api: Api, scenario_id: str) -> None:
    scenario = _scenario(scenario_id, api)
    truth = scenario["truth"]
    body = api.body(truth["tools"])
    reply, entry, _ = _ask(api, scenario, body, 2)
    assert (reply.status, entry["violation"]) == (400, "tool_result_missing")
    assert entry["request"]["tool_results"] == 0
    # A result that names another id does not count.
    (call_id, name, arguments), *_ = _truth_calls(truth["turns"][0])
    api.add_turn(body, [(f"{call_id}x", name, arguments)])
    reply, entry, _ = _ask(api, scenario, body, 2)
    assert (reply.status, entry["violation"], entry["request"]["tool_results"]) == (
        400,
        "tool_result_missing",
        0,
    )


@pytest.mark.parametrize("api", APIS, ids=lambda a: a.name)
def test_every_earlier_result_is_needed(api: Api) -> None:
    scenario = _scenario("agent.loop", api)
    truth = scenario["truth"]
    first, second, _ = truth["turns"]
    body = api.body(truth["tools"])
    # Call 3 with the result of call 2 only: the result of call 1 is missing.
    api.add_turn(body, _truth_calls(second))
    reply, entry, _ = _ask(api, scenario, body, 3)
    assert (reply.status, entry["violation"], entry["request"]["tool_results"]) == (
        400,
        "tool_result_missing",
        1,
    )
    api.add_turn(body, _truth_calls(first))
    reply, entry, _ = _ask(api, scenario, body, 3)
    assert (reply.status, entry["violation"], entry["request"]["tool_results"]) == (200, None, 2)


@pytest.mark.parametrize(("api", "scenario_id"), _params())
def test_the_journal_never_records_arguments_or_results(api: Api, scenario_id: str) -> None:
    scenario = _scenario(scenario_id, api)
    truth = scenario["truth"]
    body = api.body(truth["tools"])
    for call, turn in enumerate(truth["turns"], 1):
        _, entry, _ = _ask(api, scenario, body, call)
        assert CANARY not in json.dumps(entry)
        assert "Paris" not in json.dumps(entry)
        api.add_turn(body, _truth_calls(turn))


@pytest.mark.parametrize(("api", "scenario_id"), _params())
def test_same_input_gives_same_bytes(api: Api, scenario_id: str) -> None:
    scenario = _scenario(scenario_id, api)
    body = api.body(scenario["truth"]["tools"])
    first, first_entry, _ = _ask(api, scenario, body, 1)
    again, again_entry, _ = _ask(api, scenario, body, 1)
    assert (first, first_entry) == (again, again_entry)


@pytest.mark.parametrize("api", APIS, ids=lambda a: a.name)
def test_scenarios_without_tools_journal_as_before(api: Api) -> None:
    scenario = _scenario("chat.basic", api)
    _, entry, _ = _ask(api, scenario, api.body([]), 1)
    assert entry["expected"] is True
    assert not {"tools", "tool_results"} & set(entry["request"])


# --- per API ------------------------------------------------------------------------------


def test_openai_arguments_are_a_json_string() -> None:
    api = APIS[0]
    scenario = _scenario("tool.call", api)
    _, _, served = _ask(api, scenario, api.body(["get_weather"]), 1)
    (tool_call,) = served["choices"][0]["message"]["tool_calls"]
    assert tool_call == {
        "id": "call_canitrace_1",
        "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city":"Paris"}'},
    }


def test_azure_tool_turn_keeps_its_content_filter_results() -> None:
    api = APIS[1]
    _, _, served = _ask(api, _scenario("tool.call", api), api.body(["get_weather"]), 1)
    assert set(served["choices"][0]["content_filter_results"]) == {
        "hate",
        "self_harm",
        "sexual",
        "violence",
    }
    assert served["prompt_filter_results"]


def test_gemini_signs_the_first_function_call_part() -> None:
    _, _, served = _ask(GEMINI, _scenario("tool.call", GEMINI), GEMINI.body(["get_weather"]), 1)
    (part,) = served["candidates"][0]["content"]["parts"]
    assert part == {
        "functionCall": {
            "id": "call_canitrace_1",
            "name": "get_weather",
            "args": {"city": "Paris"},
        },
        "thoughtSignature": gemini_generate_content.THOUGHT_SIGNATURE,
    }


def test_gemini_results_are_matched_by_name_and_id() -> None:
    scenario = _scenario("tool.call", GEMINI)
    body = GEMINI.body(["get_weather"])
    # The right id under another function's name does not answer the call.
    GEMINI.add_turn(body, [("call_canitrace_1", "get_time", {})])
    reply, entry, _ = _ask(GEMINI, scenario, body, 2)
    assert (reply.status, entry["violation"]) == (400, "tool_result_missing")
    # Nor does the right name without the id the call had.
    body = GEMINI.body(["get_weather"])
    body["contents"].append(
        {"role": "user", "parts": [{"functionResponse": {"name": "get_weather", "response": {}}}]}
    )
    reply, entry, _ = _ask(GEMINI, scenario, body, 2)
    assert (reply.status, entry["violation"]) == (400, "tool_result_missing")


def test_gemini_matches_by_name_alone_when_the_call_had_no_id() -> None:
    # The outcome ADR-0033 allows if the real API sends no FunctionCall.id.
    scenario = json.loads(json.dumps(_scenario("tool.call", GEMINI)))
    del scenario["truth"]["turns"][0]["tool_calls"][0]["id"]
    scenario["truth"]["unreported"] = ["tool_call_id"]
    _, _, served = _ask(GEMINI, scenario, GEMINI.body(["get_weather"]), 1)
    assert "id" not in served["candidates"][0]["content"]["parts"][0]["functionCall"]
    body = GEMINI.body(["get_weather"])
    body["contents"].append(
        {"role": "user", "parts": [{"functionResponse": {"name": "get_weather", "response": {}}}]}
    )
    reply, entry, _ = _ask(GEMINI, scenario, body, 2)
    assert (reply.status, entry["violation"], entry["request"]["tool_results"]) == (200, None, 1)


@pytest.mark.parametrize("api", APIS, ids=lambda a: a.name)
def test_tool_violations_use_the_apis_error_envelope(api: Api) -> None:
    scenario = _scenario("tool.call", api)
    plain = _scenario("chat.basic", api)
    tool_reply, _, tool_error = _ask(api, scenario, api.body([]), 1)
    # A model mismatch on chat.basic: the same envelope, another violation.
    body = api.body([])
    if "model" in body:
        body["model"] = "other"
        other_reply, _, other_error = _ask(api, plain, body, 1)
    else:
        other_reply, _, other_error = _ask(api, plain, body, 2)
    assert tool_reply.status == 400
    assert _keys(tool_error) == _keys(other_error)
    assert dict(tool_reply.headers).keys() == dict(other_reply.headers).keys()


def _keys(value: object) -> object:
    if isinstance(value, dict):
        return {k: _keys(v) for k, v in sorted(cast(Doc, value).items())}
    return type(value).__name__


# --- Anthropic: beta threads --------------------------------------------------------------


def _continuation(previous: str, calls: list[Call], tools: list[str] | None = None) -> Doc:
    """A request that continues a beta thread: only the new turn's messages, no tools."""
    body: Doc = {
        "model": "mock-chat",
        "max_tokens": 64,
        "messages": [],
        "thread": {"type": "continue", "previous_message_id": previous},
    }
    if tools is not None:
        body["tools"] = [{"name": n, "input_schema": _schema()} for n in tools]
    results = [{"type": "tool_result", "tool_use_id": i, "content": CANARY} for i, _, _ in calls]
    body["messages"].append({"role": "user", "content": results})
    return body


def test_a_thread_continuation_stands_for_the_earlier_turns() -> None:
    scenario = _scenario("agent.loop", ANTHROPIC)
    first, second, _ = scenario["truth"]["turns"]
    body = {**ANTHROPIC.body(scenario["truth"]["tools"]), "thread": {"type": "create"}}
    reply, entry, _ = _ask(ANTHROPIC, scenario, body, 1)
    assert (reply.status, entry["request"]["thread"]) == (200, "create")
    for call, previous in ((2, first), (3, second)):
        body = _continuation(previous["response_id"], _truth_calls(previous))
        reply, entry, _ = _ask(ANTHROPIC, scenario, body, call)
        assert (reply.status, entry["violation"]) == (200, None)
        assert entry["request"]["thread"] == "continue"
        assert (entry["request"]["tools"], entry["request"]["tool_results"]) == ([], 1)


def test_a_thread_continuation_needs_the_previous_turns_results() -> None:
    scenario = _scenario("agent.loop", ANTHROPIC)
    first, second, _ = scenario["truth"]["turns"]
    # The results of the turn before the previous one do not stand in for the previous turn's.
    body = _continuation(second["response_id"], _truth_calls(first))
    reply, entry, _ = _ask(ANTHROPIC, scenario, body, 3)
    assert (reply.status, entry["violation"]) == (400, "tool_result_missing")


def test_a_thread_continuation_from_another_reply_is_not_one() -> None:
    scenario = _scenario("agent.loop", ANTHROPIC)
    first, second, _ = scenario["truth"]["turns"]
    # Call 3 continuing from the first reply skips a turn: the request is read as it stands.
    body = _continuation(first["response_id"], _truth_calls(second))
    reply, entry, _ = _ask(ANTHROPIC, scenario, body, 3)
    assert (reply.status, entry["violation"]) == (400, "tools_missing")


def test_tools_a_thread_continuation_declares_are_checked() -> None:
    scenario = _scenario("agent.loop", ANTHROPIC)
    first = scenario["truth"]["turns"][0]
    body = _continuation(first["response_id"], _truth_calls(first), tools=["get_time"])
    reply, entry, _ = _ask(ANTHROPIC, scenario, body, 2)
    assert (reply.status, entry["violation"]) == (400, "tools_missing")


def test_only_anthropic_scenarios_with_tools_journal_the_thread() -> None:
    _, entry, _ = _ask(ANTHROPIC, _scenario("chat.basic", ANTHROPIC), ANTHROPIC.body([]), 1)
    assert "thread" not in entry["request"]
    scenario = _scenario("tool.call", ANTHROPIC)
    _, entry, _ = _ask(ANTHROPIC, scenario, ANTHROPIC.body(["get_weather"]), 1)
    assert entry["request"]["thread"] is None
