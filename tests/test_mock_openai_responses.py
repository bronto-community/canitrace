"""The OpenAI Responses API mock, driven by the official OpenAI SDK (the repository's pin).

Every scenario, not streamed and streamed: ``responses.create``, ``responses.create(stream=True)``
with the raw events, and the SDK's ``responses.stream`` helper, which accumulates the events
into a Response and refuses a stream that breaks the protocol. The SDK must read the true values;
the journal must record each request as expected, with whether it streamed.
"""

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import openai
import pytest
from openai.types.responses import FunctionToolParam, Response, ResponseInputItemParam

from canitrace.mock import openai_responses
from canitrace.mock.openai_chat import Request
from tests.mock_helpers import SECRET, journal, running, scenario

Doc = dict[str, Any]
API = openai_responses.API
MODEL = "mock-chat"
PROMPT = "What is the weather in Paris?"
CANARY = "canitrace-tool-content-must-never-be-journaled"
MODES = ("create", "create-stream", "stream-helper")
TEXT_EVENTS = [
    "response.created",
    "response.in_progress",
    "response.output_item.added",
    "response.content_part.added",
    "response.output_text.delta",
    "response.output_text.delta",
    "response.output_text.delta",
    "response.output_text.done",
    "response.content_part.done",
    "response.output_item.done",
    "response.completed",
]
TOOL_EVENTS = [
    "response.created",
    "response.in_progress",
    "response.output_item.added",
    "response.function_call_arguments.delta",
    "response.function_call_arguments.done",
    "response.output_item.done",
    "response.completed",
]


def _client(url: str) -> openai.OpenAI:
    return openai.OpenAI(base_url=f"{url}/v1", api_key=SECRET, max_retries=0, timeout=5)


def _tools(names: list[str]) -> list[FunctionToolParam]:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    }
    return [{"type": "function", "name": n, "parameters": schema, "strict": True} for n in names]


def _ask(client: openai.OpenAI, mode: str, **kwargs: Any) -> tuple[Response, list[str]]:
    """One request in the given mode: the final Response and the event types seen."""
    if mode == "create":
        return cast(Response, client.responses.create(model=MODEL, **kwargs)), []
    if mode == "create-stream":
        events = list(client.responses.create(model=MODEL, stream=True, **kwargs))
        assert [e.sequence_number for e in events] == list(range(len(events)))
        (completed,) = [e for e in events if e.type == "response.completed"]
        return completed.response, [e.type for e in events]
    with client.responses.stream(model=MODEL, **kwargs) as stream:
        types = [e.type for e in stream]
        return stream.get_final_response(), types


def _assert_usage(response: Response, turn: Doc) -> None:
    assert response.usage is not None
    assert response.usage.input_tokens == turn["input_tokens"]
    assert response.usage.output_tokens == turn["output_tokens"]
    assert response.usage.total_tokens == turn["input_tokens"] + turn["output_tokens"]
    cached = response.usage.input_tokens_details.cached_tokens
    assert cached == turn.get("cache_read_input_tokens", 0)


# --- one call -----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_reads_the_true_values(scenario_id: str, mode: str, tmp_path: Path) -> None:
    truth = scenario(scenario_id, API)["truth"]
    path = tmp_path / "journal.jsonl"
    with running(scenario_id, path, API) as server:
        response, events = _ask(_client(server.url), mode, input=PROMPT)
    assert response.id == truth["response_id"]
    assert response.model == truth["response_model"]
    assert response.status == truth["finish_reasons"][0] == "completed"
    assert response.output_text == openai_responses.CONTENT
    _assert_usage(response, truth)
    if mode != "create":
        assert events == TEXT_EVENTS
    (entry,) = journal(path)
    assert (entry["expected"], entry["violation"]) == (True, None)
    assert entry["request"]["stream"] is (True if mode != "create" else None)
    assert entry["request"]["message_count"] == 1
    assert entry["request"]["user_agent"].startswith("OpenAI/Python")
    assert SECRET not in json.dumps(entry)


@pytest.mark.parametrize("mode", MODES)
def test_sdk_raises_rate_limit_error(mode: str, tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.error", path, API) as server, pytest.raises(openai.RateLimitError) as raised:
        _ask(_client(server.url), mode, input=PROMPT)
    assert raised.value.status_code == 429
    assert raised.value.code == "rate_limit_exceeded"
    (entry,) = journal(path)
    assert (entry["expected"], entry["response"]["status"]) == (True, 429)


# --- tool turns ---------------------------------------------------------------------------


def _run_loop(
    url: str, scenario_id: str, mode: str, *, chain: bool = False
) -> list[tuple[Response, list[str]]]:
    """The application's loop: ask, run every function call, send the results, until text.

    ``chain``: continue each stored response by ``previous_response_id`` with only the new
    items, instead of sending the whole conversation again."""
    truth = scenario(scenario_id, API)["truth"]
    client = _client(url)
    tools = _tools(truth["tools"])
    items: list[ResponseInputItemParam] = [{"role": "user", "content": PROMPT}]
    previous: str | None = None
    replies: list[tuple[Response, list[str]]] = []
    for _ in range(truth["calls"]):
        extra: Doc = {"previous_response_id": previous} if previous else {}
        response, events = _ask(client, mode, input=items, tools=tools, **extra)
        replies.append((response, events))
        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:
            break
        new: list[ResponseInputItemParam] = [
            {"type": "function_call_output", "call_id": c.call_id, "output": CANARY} for c in calls
        ]
        if chain:
            items, previous = new, response.id
        else:
            items = [*items, *cast(list[ResponseInputItemParam], response.output), *new]
    return replies


def _assert_turns(scenario_id: str, replies: list[tuple[Response, list[str]]], mode: str) -> None:
    truth = scenario(scenario_id, API)["truth"]
    assert len(replies) == len(truth["turns"])
    for (response, events), turn in zip(replies, truth["turns"], strict=True):
        assert response.id == turn["response_id"]
        assert response.model == truth["response_model"]
        assert response.status == turn["finish_reasons"][0]
        _assert_usage(response, turn)
        calls = [item for item in response.output if item.type == "function_call"]
        assert [(c.call_id, c.name, json.loads(c.arguments)) for c in calls] == [
            (c["id"], c["name"], c["arguments"]) for c in turn.get("tool_calls", [])
        ]
        assert response.output_text == ("" if calls else openai_responses.CONTENT)
        if mode != "create":
            assert events == (TOOL_EVENTS if calls else TEXT_EVENTS)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("scenario_id", ["tool.call", "agent.loop"])
def test_sdk_runs_the_tool_script(scenario_id: str, mode: str, tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running(scenario_id, path, API) as server:
        replies = _run_loop(server.url, scenario_id, mode)
    _assert_turns(scenario_id, replies, mode)
    truth = scenario(scenario_id, API)["truth"]
    entries = journal(path)
    assert [e["violation"] for e in entries] == [None] * truth["calls"]
    assert [e["request"]["tool_results"] for e in entries] == list(range(truth["calls"]))
    assert all(e["request"]["tools"] == sorted(truth["tools"]) for e in entries)
    assert all(e["request"]["previous_response"] is False for e in entries)
    assert CANARY not in path.read_text()
    assert "Paris" not in path.read_text()


@pytest.mark.parametrize("mode", ["create", "stream-helper"])
def test_sdk_chains_responses_by_id(mode: str, tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("agent.loop", path, API) as server:
        replies = _run_loop(server.url, "agent.loop", mode, chain=True)
    _assert_turns("agent.loop", replies, mode)
    entries = journal(path)
    assert [e["violation"] for e in entries] == [None, None, None]
    assert [e["request"]["previous_response"] for e in entries] == [False, True, True]
    assert [e["request"]["tool_results"] for e in entries] == [0, 1, 1]


def test_async_sdk_streams_the_agent_loop(tmp_path: Path) -> None:
    """The async client, as agent frameworks use it, with the stream helper."""
    truth = scenario("agent.loop", API)["truth"]

    async def loop(url: str) -> list[Response]:
        client = openai.AsyncOpenAI(base_url=f"{url}/v1", api_key=SECRET, max_retries=0)
        items: list[ResponseInputItemParam] = [{"role": "user", "content": PROMPT}]
        replies: list[Response] = []
        for _ in range(truth["calls"]):
            async with client.responses.stream(
                model=MODEL, input=items, tools=_tools(truth["tools"])
            ) as stream:
                response = await stream.get_final_response()
            replies.append(response)
            calls = [item for item in response.output if item.type == "function_call"]
            items = [
                *items,
                *cast(list[ResponseInputItemParam], response.output),
                *(
                    cast(
                        ResponseInputItemParam,
                        {"type": "function_call_output", "call_id": c.call_id, "output": "x"},
                    )
                    for c in calls
                ),
            ]
        await client.close()
        return replies

    path = tmp_path / "journal.jsonl"
    with running("agent.loop", path, API) as server:
        replies = asyncio.run(loop(server.url))
    assert [r.id for r in replies] == [t["response_id"] for t in truth["turns"]]
    assert replies[-1].output_text == openai_responses.CONTENT
    assert [e["violation"] for e in journal(path)] == [None, None, None]


# --- the pure core ------------------------------------------------------------------------


def _request(body: Doc | bytes, *, path: str = "/v1/responses", seq: int = 1) -> Request:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Request(seq, "POST", path, [("content-type", "application/json")], raw, seq)


def _respond(scenario_id: str, body: Doc | bytes, **kwargs: Any) -> tuple[int, Doc, bytes]:
    reply, entry = openai_responses.respond(scenario(scenario_id, API), _request(body, **kwargs))
    return reply.status, entry, reply.body


@pytest.mark.parametrize(
    ("body", "violation"),
    [
        ({"model": MODEL}, "missing_input"),
        ({"model": MODEL, "input": []}, "missing_input"),
        ({"model": MODEL, "input": ""}, "missing_input"),
        ({"model": "other", "input": PROMPT}, "model_mismatch"),
        ({"model": MODEL, "input": PROMPT, "stream": "yes"}, "invalid_stream"),
        (b"[]", "invalid_json"),
    ],
)
def test_violations_use_openais_error_envelope(body: Doc | bytes, violation: str) -> None:
    status, entry, served = _respond("chat.basic", body)
    assert (status, entry["violation"], entry["expected"]) == (400, violation, False)
    error = json.loads(served)["error"]
    assert set(error) == {"message", "type", "param", "code"}
    assert error["code"] == violation


def test_other_routes_are_unknown() -> None:
    status, entry, _ = _respond(
        "chat.basic", {"model": MODEL, "input": PROMPT}, path="/v1/chat/completions"
    )
    assert (status, entry["violation"]) == (404, "unknown_route")


def test_too_many_requests() -> None:
    status, entry, _ = _respond("chat.basic", {"model": MODEL, "input": PROMPT}, seq=2)
    assert (status, entry["violation"]) == (400, "too_many_requests")


@pytest.mark.parametrize("stream", [False, True])
def test_same_request_gives_same_bytes(stream: bool) -> None:
    body = {"model": MODEL, "input": PROMPT, "stream": stream}
    first, again = _respond("chat.cached", body), _respond("chat.cached", body)
    assert first == again


def test_a_stream_is_server_sent_events_without_done() -> None:
    body = {"model": MODEL, "input": PROMPT, "stream": True}
    reply, _ = openai_responses.respond(scenario("chat.basic", API), _request(body))
    assert dict(reply.headers)["content-type"].startswith("text/event-stream")
    blocks = reply.body.decode().strip("\n").split("\n\n")
    for block in blocks:
        event, data = block.split("\n")
        assert event.removeprefix("event: ") == json.loads(data.removeprefix("data: "))["type"]
    assert "[DONE]" not in reply.body.decode()
    deltas = [json.loads(b.split("\n")[1][6:]) for b in blocks if "output_text.delta" in b]
    assert "".join(d["delta"] for d in deltas) == openai_responses.CONTENT


def test_a_wrong_previous_response_id_needs_every_earlier_result() -> None:
    truth = scenario("agent.loop", API)["truth"]
    second = truth["turns"][1]["tool_calls"][0]
    body = {
        "model": MODEL,
        "previous_response_id": "resp_other",
        "input": [{"type": "function_call_output", "call_id": second["id"], "output": "x"}],
        "tools": _tools(truth["tools"]),
    }
    status, entry, _ = _respond("agent.loop", body, seq=3)
    assert (status, entry["violation"]) == (400, "tool_result_missing")
    body["previous_response_id"] = truth["turns"][1]["response_id"]
    status, entry, _ = _respond("agent.loop", body, seq=3)
    assert (status, entry["violation"]) == (200, None)
