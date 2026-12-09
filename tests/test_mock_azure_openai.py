"""The Azure OpenAI chat completions mock: its pure core, the server and the CLI (ADR-0025)."""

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
from canitrace.mock.azure_openai_chat import (
    API,
    CONTENT,
    FILTER_CATEGORIES,
    PROMPT_DETECTIONS,
    RATE_LIMITED,
    ROUTE,
    request_id,
    respond,
)
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Request, journal_line, script_sha256
from tests.mock_helpers import SCENARIOS, SECRET, chat_body, journal, running, scenario

Doc = dict[str, Any]
MODEL = "gpt-5-mini"
PATH = "/openai/v1/chat/completions"
"""The path the OpenAI client sends with base_url ``<endpoint>/openai/v1/`` (Azure's v1 API)."""
SAFE = {"filtered": False, "severity": "safe"}


def azure(scenario_id: str) -> Doc:
    return scenario(scenario_id, API)


def azure_request(
    body: bytes | None = None,
    *,
    seq: int = 1,
    call: int | None = None,
    method: str = "POST",
    path: str = PATH,
    headers: list[tuple[str, str]] | None = None,
) -> Request:
    if body is None:
        body = json.dumps(chat_body(model=MODEL)).encode()
    default = [("Content-Type", "application/json"), ("Authorization", f"Bearer {SECRET}")]
    return Request(seq, method, path, default if headers is None else headers, body, call)


def test_route_is_openais_under_the_azure_prefix() -> None:
    assert ROUTE == ("POST", PATH)


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_request_is_expected(scenario_id: str) -> None:
    reply, entry = respond(azure(scenario_id), azure_request())
    assert entry["expected"] is True
    assert entry["violation"] is None
    assert reply.status == (429 if scenario_id == "chat.error" else 200)
    assert dict(reply.headers) == {
        "content-type": "application/json",
        "apim-request-id": "00000000-0000-4000-8000-000000000001",
    }
    # Azure documents no openai-* header, so the mock sends none (OBI recognises OpenAI by them).
    assert not [name for name, _ in reply.headers if name.startswith("openai-")]


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_success_body_serves_the_truth_with_azures_additions(scenario_id: str) -> None:
    truth = azure(scenario_id)["truth"]
    reply, _ = respond(azure(scenario_id), azure_request())
    body = json.loads(reply.body)
    assert body["id"] == truth["response_id"]
    assert body["model"] == truth["response_model"]
    (choice,) = body["choices"]
    assert choice["finish_reason"] == truth["finish_reasons"][0]
    assert choice["message"]["content"] == CONTENT
    usage = body["usage"]
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (
        truth["input_tokens"],
        truth["output_tokens"],
    )
    cached = usage["prompt_tokens_details"]["cached_tokens"]
    assert cached == truth.get("cache_read_input_tokens", 0)
    filters = dict.fromkeys(FILTER_CATEGORIES, SAFE)
    assert choice["content_filter_results"] == filters
    undetected = {name: {"filtered": False, "detected": False} for name in PROMPT_DETECTIONS}
    prompt = {**filters, **undetected}
    assert body["prompt_filter_results"] == [{"prompt_index": 0, "content_filter_results": prompt}]
    assert "service_tier" not in body


def test_azure_truth_differs_from_openai_only_where_the_provider_does() -> None:
    for scenario_id in SCENARIOS:
        theirs, ours = scenario(scenario_id)["truth"], azure(scenario_id)["truth"]
        assert ours["provider"] == "azure.ai.openai"
        assert ours["request_model"] == MODEL
        if "response_model" in ours:
            assert ours["response_model"] == "gpt-5-mini-2025-08-07"
        same = set(theirs) - {"provider", "request_model", "response_model"}
        assert {k: ours[k] for k in same} == {k: theirs[k] for k in same}
        assert set(ours) == set(theirs)


def test_error_scenario_is_a_rate_limit_in_azures_envelope() -> None:
    reply, _ = respond(azure("chat.error"), azure_request(seq=3, call=1))
    assert reply.status == 429
    assert json.loads(reply.body) == {"error": {"code": "429", "message": RATE_LIMITED}}
    assert dict(reply.headers)["apim-request-id"] == request_id(azure_request(seq=3))


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_same_input_gives_same_bytes(scenario_id: str) -> None:
    first = respond(azure(scenario_id), azure_request())
    second = respond(azure(scenario_id), azure_request())
    assert first == second
    assert (
        first[0].body
        == json.dumps(json.loads(first[0].body), sort_keys=True, separators=(",", ":")).encode()
    )


@pytest.mark.parametrize(
    ("req", "status", "violation"),
    [
        (azure_request(path="/v1/chat/completions"), 404, "unknown_route"),
        (azure_request(path=f"/openai/deployments/{MODEL}/chat/completions"), 404, "unknown_route"),
        (azure_request(method="GET"), 404, "unknown_route"),
        (azure_request(b"x" * (MAX_BODY_BYTES + 1)), 413, "body_too_large"),
        (azure_request(seq=2), 400, "too_many_requests"),
        (azure_request(b"not json"), 400, "invalid_json"),
        (azure_request(json.dumps(chat_body(model="gpt-5")).encode()), 404, "model_mismatch"),
        (
            azure_request(json.dumps(chat_body(model=MODEL, messages=[])).encode()),
            400,
            "missing_messages",
        ),
        (
            azure_request(json.dumps(chat_body(model=MODEL, stream=True)).encode()),
            400,
            "stream_unsupported",
        ),
    ],
)
def test_violations_are_rejected_and_journaled(req: Request, status: int, violation: str) -> None:
    reply, entry = respond(azure("chat.basic"), req)
    assert reply.status == status
    assert entry["expected"] is False
    assert entry["violation"] == violation
    error = json.loads(reply.body)["error"]
    assert isinstance(error["code"], str)
    assert "canitrace mock" in error["message"]


def test_journal_entry_records_the_request_without_secrets() -> None:
    headers = [
        ("Content-Type", "application/json"),
        ("Authorization", f"Bearer {SECRET}"),
        ("api-key", SECRET),
        ("User-Agent", "OpenAI/Python 3.66.0"),
        ("X-Stainless-Package-Version", "3.66.0"),
        ("traceparent", "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"),
    ]
    _, entry = respond(azure("chat.basic"), azure_request(headers=headers))
    facts = entry["request"]
    assert (facts["model"], facts["message_count"], facts["stream"]) == (MODEL, 1, None)
    assert facts["user_agent"] == "OpenAI/Python 3.66.0"
    assert facts["x_stainless"] == {"x-stainless-package-version": "3.66.0"}
    assert {"authorization", "api-key", "traceparent"} <= set(facts["header_names"])
    line = journal_line(entry)
    assert SECRET.encode() not in line
    assert b"0af7651916cd43dd8448eb211c80319c" not in line


def test_refuses_a_scenario_for_another_api() -> None:
    with pytest.raises(ValueError, match=API):
        respond(scenario("chat.basic"), azure_request())


# --- the server ---------------------------------------------------------------------------


def _post(url: str, path: str, body: Doc) -> tuple[int, Doc, dict[str, str]]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    conn.request("POST", path, json.dumps(body).encode(), {"api-key": SECRET})
    response = conn.getresponse()
    result = response.status, json.loads(response.read()), dict(response.getheaders())
    conn.close()
    return result


def test_server_counts_only_the_served_route(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        probe, _, _ = _post(server.url, "/v1/chat/completions", chat_body(model=MODEL))
        status, body, headers = _post(server.url, f"{PATH}?api-version=v1", chat_body(model=MODEL))
    assert (probe, status) == (404, 200)
    assert body["id"] == "chatcmpl-canitrace-basic-1"
    assert headers["apim-request-id"] == "00000000-0000-4000-8000-000000000002"
    assert [e["violation"] for e in journal(path)] == ["unknown_route", None]
    assert SECRET.encode() not in path.read_bytes()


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
        assert info["script_sha256"] == script_sha256(azure("chat.error"))
        assert info["mock_version"] == canitrace.__version__
        status, body, _ = _post(str(info["url"]), PATH, chat_body(model=MODEL))
        assert status == 429
        assert body["error"]["code"] == "429"
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    assert [e["response"]["status"] for e in journal(path)] == [429]
