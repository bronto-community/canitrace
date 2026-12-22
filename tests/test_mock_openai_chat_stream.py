"""Streamed Chat Completions replies: the same reply as server-sent events, read by the
official OpenAI SDK (the repository's pin), with and without ``stream_options.include_usage``.
"""

import json
from pathlib import Path
from typing import Any

import openai
import pytest

from canitrace.mock import openai_chat, script
from canitrace.mock.openai_chat import CONTENT, respond
from tests.mock_helpers import SECRET, chat_body, journal, request, running, scenario

Doc = dict[str, Any]
MODEL = "mock-chat"
MESSAGES: list[Any] = [{"role": "user", "content": "Say something."}]


def _client(url: str) -> openai.OpenAI:
    return openai.OpenAI(base_url=f"{url}/v1", api_key=SECRET, max_retries=0, timeout=5)


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
@pytest.mark.parametrize("include_usage", [False, True])
def test_sdk_reads_the_streamed_reply(
    scenario_id: str, include_usage: bool, tmp_path: Path
) -> None:
    truth = scenario(scenario_id)["truth"]
    path = tmp_path / "journal.jsonl"
    options: Any = {"include_usage": True} if include_usage else openai.NOT_GIVEN
    with running(scenario_id, path) as server:
        stream = _client(server.url).chat.completions.create(
            model=MODEL, messages=MESSAGES, stream=True, stream_options=options
        )
        chunks = list(stream)
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text == CONTENT
    assert {c.id for c in chunks} == {truth["response_id"]}
    assert {c.model for c in chunks} == {truth["response_model"]}
    finishes = [c.choices[0].finish_reason for c in chunks if c.choices]
    assert finishes[-1] == truth["finish_reasons"][0]
    assert finishes[:-1] == [None] * (len(finishes) - 1)
    usages = [c.usage for c in chunks if c.usage is not None]
    if include_usage:
        assert chunks[-1].choices == []
        (usage,) = usages
        assert usage.prompt_tokens == truth["input_tokens"]
        assert usage.completion_tokens == truth["output_tokens"]
        assert usage.total_tokens == truth["input_tokens"] + truth["output_tokens"]
        assert usage.prompt_tokens_details is not None
        assert usage.prompt_tokens_details.cached_tokens == truth.get("cache_read_input_tokens", 0)
    else:
        assert usages == []
    (entry,) = journal(path)
    assert (entry["expected"], entry["violation"]) == (True, None)
    assert entry["request"]["stream"] is True
    assert SECRET not in json.dumps(entry)


def test_a_streamed_tool_turn_carries_the_tool_calls() -> None:
    truth = scenario("tool.call")["truth"]
    turn = script.reply_truth(truth, 1)
    body = chat_body(
        stream=True,
        tools=[
            {"type": "function", "function": {"name": n, "parameters": {"type": "object"}}}
            for n in truth["tools"]
        ],
    )
    reply, entry = respond(scenario("tool.call"), request(json.dumps(body).encode()))
    assert (reply.status, entry["violation"]) == (200, None)
    events = [
        json.loads(line[6:])
        for line in reply.body.decode().split("\n\n")
        if line.startswith("data: {")
    ]
    called = [
        t["function"]["name"]
        for e in events
        for c in e["choices"]
        for t in c["delta"].get("tool_calls", [])
    ]
    assert called == [c["name"] for c in turn["tool_calls"]]
    assert all(not e["choices"][0]["delta"].get("content") for e in events if e["choices"])


def test_a_stream_is_server_sent_events_ending_in_done() -> None:
    body = chat_body(stream=True, stream_options={"include_usage": True})
    reply, _ = respond(scenario("chat.basic"), request(json.dumps(body).encode()))
    headers = dict(reply.headers)
    assert headers["content-type"] == openai_chat.EVENT_STREAM
    assert reply.body.endswith(b"data: [DONE]\n\n")
    assert reply.body.startswith(b"data: {")


def test_a_stream_is_not_streamed_unless_asked() -> None:
    for stream in (None, False):
        body = chat_body() if stream is None else chat_body(stream=stream)
        reply, _ = respond(scenario("chat.basic"), request(json.dumps(body).encode()))
        assert dict(reply.headers)["content-type"] == "application/json"
        assert json.loads(reply.body)["object"] == "chat.completion"


def test_the_same_streamed_request_gives_the_same_bytes() -> None:
    raw = json.dumps(chat_body(stream=True, stream_options={"include_usage": True})).encode()
    first = respond(scenario("chat.basic"), request(raw))
    second = respond(scenario("chat.basic"), request(raw))
    assert first == second
