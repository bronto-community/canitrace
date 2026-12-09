"""The Gemini API generateContent mock: its pure core, the server and the CLI (ADR-0023)."""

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
from canitrace.mock.gemini_generate_content import (
    API,
    CONTENT,
    CONTENT_TYPE,
    EXHAUSTED,
    SERVICE_TIER,
    THOUGHT_SIGNATURE,
    respond,
    served,
)
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Request, journal_line, script_sha256
from tests.mock_helpers import SCENARIOS, SECRET, journal, running, scenario

Doc = dict[str, Any]
MODEL = "gemini-3.5-flash-lite"
PATH = f"/v1/models/{MODEL}:generateContent"
"""The path the Google GenAI SDK sends to the Gemini API by default (API version v1)."""


def gemini(scenario_id: str) -> Doc:
    return scenario(scenario_id, API)


def generate_body(**overrides: object) -> Doc:
    body: Doc = {
        "contents": [{"parts": [{"text": "Hello."}], "role": "user"}],
        "generationConfig": {"maxOutputTokens": 64},
    }
    body.update(overrides)
    return body


def generate_request(
    body: bytes | None = None,
    *,
    seq: int = 1,
    call: int | None = None,
    method: str = "POST",
    path: str = PATH,
    headers: list[tuple[str, str]] | None = None,
) -> Request:
    if body is None:
        body = json.dumps(generate_body()).encode()
    default = [("Content-Type", "application/json"), ("x-goog-api-key", SECRET)]
    return Request(seq, method, path, default if headers is None else headers, body, call)


# --- the pure core ------------------------------------------------------------------------


def test_served_route_has_the_model_in_its_path() -> None:
    assert served("POST", PATH)
    assert served("POST", "/v1/models/other:generateContent")
    assert served("POST", f"/v1/models/{MODEL}:streamGenerateContent")
    assert not served("GET", PATH)
    assert not served("POST", f"/v1beta/models/{MODEL}:generateContent")
    assert not served("POST", f"/v1/models/{MODEL}:countTokens")
    assert not served("POST", "/v1/models/a/b:generateContent")


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_request_is_expected(scenario_id: str) -> None:
    reply, entry = respond(gemini(scenario_id), generate_request())
    assert entry["expected"] is True
    assert entry["violation"] is None
    headers = dict(reply.headers)
    assert headers["content-type"] == CONTENT_TYPE
    if scenario_id == "chat.error":
        assert reply.status == 429
        # Unverified for errors (ADR-0023), so not sent: OBI then does not see the error as Gemini.
        assert "x-gemini-service-tier" not in headers
    else:
        assert reply.status == 200
        assert headers["x-gemini-service-tier"] == SERVICE_TIER


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_success_body_serves_the_truth(scenario_id: str) -> None:
    truth = gemini(scenario_id)["truth"]
    reply, _ = respond(gemini(scenario_id), generate_request())
    body = json.loads(reply.body)
    assert set(body) == {"candidates", "usageMetadata", "modelVersion", "responseId"}
    (candidate,) = body["candidates"]
    parts = [{"text": CONTENT, "thoughtSignature": THOUGHT_SIGNATURE}]
    assert candidate["content"] == {"parts": parts, "role": "model"}
    assert [candidate["finishReason"]] == truth["finish_reasons"]
    assert (body["responseId"], body["modelVersion"]) == (
        truth["response_id"],
        truth["response_model"],
    )
    usage = body["usageMetadata"]
    # Gemini's prompt count includes the cached tokens, as the conventions' input count does.
    assert usage["promptTokenCount"] == truth["input_tokens"]
    assert usage["candidatesTokenCount"] == truth["output_tokens"]
    assert usage["totalTokenCount"] == truth["input_tokens"] + truth["output_tokens"]
    assert usage["serviceTier"] == SERVICE_TIER


def test_cache_counts_appear_only_when_the_cache_is_used() -> None:
    basic = json.loads(respond(gemini("chat.basic"), generate_request())[0].body)["usageMetadata"]
    cached = json.loads(respond(gemini("chat.cached"), generate_request())[0].body)["usageMetadata"]
    assert "cachedContentTokenCount" not in basic
    assert "cacheTokensDetails" not in basic
    assert (cached["promptTokenCount"], cached["cachedContentTokenCount"]) == (1310, 1280)
    assert cached["cacheTokensDetails"] == [{"modality": "TEXT", "tokenCount": 1280}]
    assert cached["promptTokensDetails"] == [{"modality": "TEXT", "tokenCount": 1310}]


def test_gemini_truth_differs_from_openai_only_where_the_provider_does() -> None:
    for scenario_id in SCENARIOS:
        theirs, ours = scenario(scenario_id)["truth"], gemini(scenario_id)["truth"]
        assert ours["provider"] == "gcp.gemini"
        assert ours["operation"] == "generate_content"
        assert ours["request_model"] == MODEL
        provider_facts = {"operation", "provider", "request_model", "response_id", "response_model"}
        same = set(theirs) - provider_facts - {"finish_reasons"}
        assert {k: ours[k] for k in same} == {k: theirs[k] for k in same}
        assert set(ours) - {"equivalents"} == set(theirs)


def test_error_scenario_is_resource_exhausted() -> None:
    reply, _ = respond(gemini("chat.error"), generate_request(seq=3, call=1))
    assert reply.status == 429
    assert json.loads(reply.body) == {
        "error": {"code": 429, "message": EXHAUSTED, "status": "RESOURCE_EXHAUSTED"}
    }


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_same_input_gives_same_bytes(scenario_id: str) -> None:
    first = respond(gemini(scenario_id), generate_request())
    second = respond(gemini(scenario_id), generate_request())
    assert first == second
    assert (
        first[0].body
        == json.dumps(json.loads(first[0].body), sort_keys=True, separators=(",", ":")).encode()
    )


@pytest.mark.parametrize(
    ("req", "status", "violation"),
    [
        (generate_request(path="/v1/messages"), 404, "unknown_route"),
        (generate_request(method="GET"), 404, "unknown_route"),
        (generate_request(b"x" * (MAX_BODY_BYTES + 1)), 400, "body_too_large"),
        (generate_request(seq=2), 400, "too_many_requests"),
        (generate_request(b"not json"), 400, "invalid_json"),
        (generate_request(b"[]"), 400, "invalid_json"),
        (
            generate_request(path="/v1/models/gemini-3.8-flash:generateContent"),
            404,
            "model_mismatch",
        ),
        (
            generate_request(json.dumps(generate_body(contents=[])).encode()),
            400,
            "missing_contents",
        ),
        (
            generate_request(path=PATH.replace(":generateContent", ":streamGenerateContent")),
            400,
            "stream_unsupported",
        ),
    ],
)
def test_violations_are_rejected_and_journaled(req: Request, status: int, violation: str) -> None:
    reply, entry = respond(gemini("chat.basic"), req)
    assert reply.status == status
    assert entry["expected"] is False
    assert entry["violation"] == violation
    error = json.loads(reply.body)["error"]
    assert error["code"] == status
    assert error["status"] == {400: "INVALID_ARGUMENT", 404: "NOT_FOUND"}[status]
    assert violation in error["message"]


def test_journal_entry_records_the_request_without_secrets() -> None:
    headers = [
        ("Content-Type", "application/json"),
        ("x-goog-api-key", SECRET),
        ("Authorization", f"Bearer {SECRET}"),
        ("user-agent", "google-genai-sdk/3.8.0 gl-python/3.14.2"),
        ("x-goog-api-client", "google-genai-sdk/3.8.0 gl-python/3.14.2"),
        ("traceparent", "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"),
    ]
    body = json.dumps(generate_body()).encode()
    _, entry = respond(gemini("chat.basic"), generate_request(body, headers=headers))
    facts = entry["request"]
    assert facts["model"] == MODEL
    assert facts["message_count"] == 1
    assert facts["stream"] is False
    assert facts["client"] == {
        "user-agent": "google-genai-sdk/3.8.0 gl-python/3.14.2",
        "x-goog-api-client": "google-genai-sdk/3.8.0 gl-python/3.14.2",
    }
    assert {"x-goog-api-key", "authorization", "traceparent"} <= set(facts["header_names"])
    line = journal_line(entry)
    assert SECRET.encode() not in line
    assert b"0af7651916cd43dd8448eb211c80319c" not in line


def test_refuses_a_scenario_for_another_api() -> None:
    with pytest.raises(ValueError, match=API):
        respond(scenario("chat.basic"), generate_request())


# --- the server ---------------------------------------------------------------------------


def _post(url: str, path: str, body: Doc) -> tuple[int, Doc, dict[str, str]]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    conn.request("POST", path, json.dumps(body).encode(), {"x-goog-api-key": SECRET})
    response = conn.getresponse()
    result = response.status, json.loads(response.read()), dict(response.getheaders())
    conn.close()
    return result


def test_server_counts_calls_on_any_model_path(tmp_path: Path) -> None:
    """A different model is the script's violation on the served route, so it counts as a call."""
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        probe, _, _ = _post(server.url, "/v1/messages", generate_body())
        other, _, _ = _post(server.url, "/v1/models/other:generateContent", generate_body())
        status, _, _ = _post(server.url, PATH, generate_body())
    assert (probe, other, status) == (404, 404, 400)
    entries = journal(path)
    assert [e["violation"] for e in entries] == [
        "unknown_route",
        "model_mismatch",
        "too_many_requests",
    ]
    assert SECRET.encode() not in path.read_bytes()


def test_server_ignores_the_query_string(tmp_path: Path) -> None:
    """The SDK adds ``?alt=sse`` to a stream; the route is the path."""
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        status, body, headers = _post(server.url, f"{PATH}?alt=json", generate_body())
    assert status == 200
    assert body["responseId"] == "canitrace-basic-1"
    assert headers["x-gemini-service-tier"] == SERVICE_TIER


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
        assert info["script_sha256"] == script_sha256(gemini("chat.error"))
        assert info["mock_version"] == canitrace.__version__
        status, body, _ = _post(str(info["url"]), PATH, generate_body())
        assert status == 429
        assert body["error"]["status"] == "RESOURCE_EXHAUSTED"
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    assert [e["response"]["status"] for e in journal(path)] == [429]
