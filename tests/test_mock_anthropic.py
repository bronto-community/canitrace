"""The Anthropic Messages mock: its pure core, the server and the CLI (ADR-0018)."""

import http.client
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

import canitrace
from canitrace.mock.anthropic_messages import API, CONTENT, RATE_LIMIT_HEADERS, respond
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Request, journal_line, script_sha256
from canitrace.mock.server import MockServer
from tests.mock_helpers import SCENARIOS, SECRET, journal, running, scenario

Doc = dict[str, Any]
PATH = "/v1/messages"


def anthropic(scenario_id: str) -> Doc:
    return scenario(scenario_id, API)


def message_body(**overrides: object) -> Doc:
    body: Doc = {
        "model": "mock-chat",
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "Hello."}],
    }
    body.update(overrides)
    return body


def message_request(
    body: bytes | None = None,
    *,
    seq: int = 1,
    call: int | None = None,
    method: str = "POST",
    path: str = PATH,
    headers: list[tuple[str, str]] | None = None,
) -> Request:
    if body is None:
        body = json.dumps(message_body()).encode()
    default = [
        ("Content-Type", "application/json"),
        ("X-Api-Key", SECRET),
        ("anthropic-version", "2023-06-01"),
    ]
    return Request(seq, method, path, default if headers is None else headers, body, call)


# --- the pure core ------------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_request_is_expected(scenario_id: str) -> None:
    reply, entry = respond(anthropic(scenario_id), message_request())
    assert entry["expected"] is True
    assert entry["violation"] is None
    assert reply.status == (429 if scenario_id == "chat.error" else 200)
    # The real API's rate-limit headers on a success only, as OBI recognises Anthropic by them.
    rate_limits = {} if scenario_id == "chat.error" else dict(RATE_LIMIT_HEADERS)
    assert dict(reply.headers) == {
        **rate_limits,
        "content-type": "application/json",
        "request-id": "req_canitrace_1",
    }


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_success_body_serves_the_truth(scenario_id: str) -> None:
    truth = anthropic(scenario_id)["truth"]
    reply, _ = respond(anthropic(scenario_id), message_request())
    body = json.loads(reply.body)
    assert body["id"] == truth["response_id"]
    assert body["type"] == "message"
    assert body["role"] == "assistant"
    assert body["model"] == truth["response_model"]
    # No citations key: the real API leaves it out when null (ADR-0018).
    assert body["content"] == [{"type": "text", "text": CONTENT}]
    assert [body["stop_reason"]] == truth["finish_reasons"]
    assert body["stop_sequence"] is None
    usage = body["usage"]
    cached = truth.get("cache_read_input_tokens", 0)
    assert usage["cache_read_input_tokens"] == cached
    assert usage["cache_creation_input_tokens"] == 0
    assert usage["output_tokens"] == truth["output_tokens"]
    # Anthropic reports input tokens without the cached ones; the truth is the conventions' sum.
    total = usage["input_tokens"] + usage["cache_read_input_tokens"]
    assert total + usage["cache_creation_input_tokens"] == truth["input_tokens"]


def test_cached_scenario_reports_most_input_as_cache_reads() -> None:
    reply, _ = respond(anthropic("chat.cached"), message_request())
    usage = json.loads(reply.body)["usage"]
    assert (usage["input_tokens"], usage["cache_read_input_tokens"]) == (30, 1280)


def test_anthropic_truth_differs_from_openai_only_where_the_provider_does() -> None:
    for scenario_id in SCENARIOS:
        theirs, ours = scenario(scenario_id)["truth"], anthropic(scenario_id)["truth"]
        assert ours["provider"] == "anthropic"
        same = set(theirs) - {"provider", "response_id", "finish_reasons"}
        assert {k: ours[k] for k in same} == {k: theirs[k] for k in same}
        assert set(ours) - {"equivalents"} == set(theirs)


def test_error_scenario_is_a_rate_limit_in_anthropic_shape() -> None:
    reply, _ = respond(anthropic("chat.error"), message_request(seq=3, call=1))
    assert reply.status == 429
    body = json.loads(reply.body)
    assert body["type"] == "error"
    assert body["error"]["type"] == "rate_limit_error"
    assert body["request_id"] == "req_canitrace_3"
    assert dict(reply.headers)["request-id"] == "req_canitrace_3"


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_same_input_gives_same_bytes(scenario_id: str) -> None:
    first = respond(anthropic(scenario_id), message_request())
    second = respond(anthropic(scenario_id), message_request())
    assert first == second
    assert (
        first[0].body
        == json.dumps(json.loads(first[0].body), sort_keys=True, separators=(",", ":")).encode()
    )


@pytest.mark.parametrize(
    ("req", "status", "violation", "kind"),
    [
        (message_request(path="/v1/chat/completions"), 404, "unknown_route", "not_found_error"),
        (message_request(method="GET"), 404, "unknown_route", "not_found_error"),
        (message_request(b"x" * (MAX_BODY_BYTES + 1)), 413, "body_too_large", "request_too_large"),
        (message_request(seq=2), 400, "too_many_requests", "invalid_request_error"),
        (message_request(b"not json"), 400, "invalid_json", "invalid_request_error"),
        (message_request(b"[]"), 400, "invalid_json", "invalid_request_error"),
        (
            message_request(json.dumps(message_body(model="other")).encode()),
            400,
            "model_mismatch",
            "invalid_request_error",
        ),
        (
            message_request(json.dumps(message_body(messages=[])).encode()),
            400,
            "missing_messages",
            "invalid_request_error",
        ),
        (
            message_request(json.dumps(message_body(max_tokens=None)).encode()),
            400,
            "missing_max_tokens",
            "invalid_request_error",
        ),
        (
            message_request(json.dumps(message_body(max_tokens=True)).encode()),
            400,
            "missing_max_tokens",
            "invalid_request_error",
        ),
        (
            message_request(json.dumps(message_body(stream=True)).encode()),
            400,
            "stream_unsupported",
            "invalid_request_error",
        ),
    ],
)
def test_violations_are_rejected_and_journaled(
    req: Request, status: int, violation: str, kind: str
) -> None:
    reply, entry = respond(anthropic("chat.basic"), req)
    assert reply.status == status
    assert entry["expected"] is False
    assert entry["violation"] == violation
    body = json.loads(reply.body)
    assert body["type"] == "error"
    assert body["error"]["type"] == kind
    assert violation in body["error"]["message"]


def test_journal_entry_records_the_request_without_secrets() -> None:
    headers = [
        ("Content-Type", "application/json"),
        ("X-Api-Key", SECRET),
        ("Authorization", f"Bearer {SECRET}"),
        ("anthropic-version", "2023-06-01"),
        ("User-Agent", "Anthropic/Python 2.18.0"),
        ("X-Stainless-Lang", "python"),
        ("traceparent", "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"),
    ]
    body = json.dumps(message_body()).encode()
    _, entry = respond(anthropic("chat.basic"), message_request(body, headers=headers))
    facts = entry["request"]
    assert facts["model"] == "mock-chat"
    assert facts["message_count"] == 1
    assert facts["stream"] is None
    assert facts["user_agent"] == "Anthropic/Python 2.18.0"
    assert facts["x_stainless"] == {"x-stainless-lang": "python"}
    assert facts["anthropic"] == {"anthropic-version": "2023-06-01"}
    assert "x-api-key" in facts["header_names"]
    assert "traceparent" in facts["header_names"]
    line = journal_line(entry)
    assert SECRET.encode() not in line
    assert b"0af7651916cd43dd8448eb211c80319c" not in line  # a per-run value, by name only


def test_refuses_a_scenario_for_another_api() -> None:
    with pytest.raises(ValueError, match=API):
        respond(scenario("chat.basic"), message_request())


# --- the server ---------------------------------------------------------------------------


def _post(url: str, path: str, body: Doc) -> tuple[int, Doc, dict[str, str]]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    conn.request("POST", path, json.dumps(body).encode(), {"x-api-key": SECRET})
    response = conn.getresponse()
    result = response.status, json.loads(response.read()), dict(response.getheaders())
    conn.close()
    return result


def test_server_speaks_the_scenarios_api(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        probe, _, _ = _post(server.url, "/v1/chat/completions", message_body())
        status, body, headers = _post(server.url, PATH, message_body())
    assert probe == 404
    assert status == 200
    assert body["id"] == anthropic("chat.basic")["truth"]["response_id"]
    assert headers["request-id"] == "req_canitrace_2"
    entries = journal(path)
    assert [e["violation"] for e in entries] == ["unknown_route", None]
    assert SECRET.encode() not in path.read_bytes()


def test_server_refuses_an_api_it_does_not_speak(tmp_path: Path) -> None:
    other = dict(anthropic("chat.basic"), api="other.api")
    with (tmp_path / "journal.jsonl").open("ab") as f, pytest.raises(ValueError, match="other"):
        MockServer(other, f)


def _wait_for(path: Path, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError(f"{path} did not appear")
        time.sleep(0.02)


def test_cli_serves_the_api_it_is_given(tmp_path: Path) -> None:
    ready, path = tmp_path / "ready.json", tmp_path / "journal.jsonl"
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    command = [sys.executable, "-m", "canitrace.mock", "--scenario", "chat.error", "--version", "1"]
    command += ["--api", API, "--journal", str(path), "--ready-file", str(ready)]
    process = subprocess.Popen(command, env=env, stderr=subprocess.PIPE)  # noqa: S603
    try:
        _wait_for(ready)
        info = json.loads(ready.read_text("utf-8"))
        assert info["script_sha256"] == script_sha256(anthropic("chat.error"))
        assert info["script_sha256"] != script_sha256(scenario("chat.error"))
        assert info["mock_version"] == canitrace.__version__
        status, body, _ = _post(str(info["url"]), PATH, message_body())
        assert (status, body["error"]["type"]) == (429, "rate_limit_error")
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    assert [e["response"]["status"] for e in journal(path)] == [429]
