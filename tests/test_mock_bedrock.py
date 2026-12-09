"""The Amazon Bedrock Converse mock: its pure core, the server and the CLI (ADR-0022)."""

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
from canitrace.mock.bedrock_converse import (
    API,
    CONTENT,
    ERROR_NAMESPACE,
    THROTTLED,
    respond,
    served,
)
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Request, journal_line, script_sha256
from tests.mock_helpers import SCENARIOS, SECRET, journal, running, scenario

Doc = dict[str, Any]
MODEL = "amazon.nova-micro-v1:0"
PATH = "/model/amazon.nova-micro-v1%3A0/converse"
"""The path botocore sends: the model id percent-encoded."""


def bedrock(scenario_id: str) -> Doc:
    return scenario(scenario_id, API)


def converse_body(**overrides: object) -> Doc:
    body: Doc = {
        "messages": [{"role": "user", "content": [{"text": "Hello."}]}],
        "inferenceConfig": {"maxTokens": 64},
    }
    body.update(overrides)
    return body


def converse_request(
    body: bytes | None = None,
    *,
    seq: int = 1,
    call: int | None = None,
    method: str = "POST",
    path: str = PATH,
    headers: list[tuple[str, str]] | None = None,
) -> Request:
    if body is None:
        body = json.dumps(converse_body()).encode()
    default = [
        ("Content-Type", "application/json"),
        ("Authorization", f"AWS4-HMAC-SHA256 Credential={SECRET}/20261208/us-east-1/bedrock"),
        ("amz-sdk-request", "attempt=1; max=1"),
    ]
    return Request(seq, method, path, default if headers is None else headers, body, call)


def _error_type(headers: tuple[tuple[str, str], ...]) -> str:
    kind, _, namespace = dict(headers)["x-amzn-ErrorType"].partition(":")
    assert namespace == ERROR_NAMESPACE
    return kind


# --- the pure core ------------------------------------------------------------------------


def test_served_route_has_the_model_in_its_path() -> None:
    assert served("POST", PATH)
    assert served("POST", "/model/other/converse")
    assert served("POST", "/model/other/converse-stream")
    assert not served("GET", PATH)
    assert not served("POST", "/model/a/b/converse")
    assert not served("POST", "/model/x/invoke")


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_request_is_expected(scenario_id: str) -> None:
    reply, entry = respond(bedrock(scenario_id), converse_request())
    assert entry["expected"] is True
    assert entry["violation"] is None
    assert reply.status == (429 if scenario_id == "chat.error" else 200)
    headers = dict(reply.headers)
    assert headers["content-type"] == "application/json"
    assert headers["x-amzn-RequestId"] == "00000000-0000-4000-8000-000000000001"
    # No InvokeModel token-count headers: a Converse response has its counts in the body only.
    assert not any(name.lower().startswith("x-amzn-bedrock-") for name in headers)


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_success_body_serves_the_truth(scenario_id: str) -> None:
    truth = bedrock(scenario_id)["truth"]
    reply, _ = respond(bedrock(scenario_id), converse_request())
    body = json.loads(reply.body)
    assert set(body) == {"output", "stopReason", "usage", "metrics"}
    assert body["output"] == {"message": {"role": "assistant", "content": [{"text": CONTENT}]}}
    assert [body["stopReason"]] == truth["finish_reasons"]
    usage = body["usage"]
    assert usage["outputTokens"] == truth["output_tokens"]
    # Bedrock reports input tokens without the cached ones; the truth is the conventions' sum.
    cached = usage.get("cacheReadInputTokens", 0) + usage.get("cacheWriteInputTokens", 0)
    assert usage["inputTokens"] + cached == truth["input_tokens"]
    assert usage["totalTokens"] == truth["input_tokens"] + truth["output_tokens"]


def test_cache_counts_appear_only_when_the_cache_is_used() -> None:
    basic = json.loads(respond(bedrock("chat.basic"), converse_request())[0].body)["usage"]
    cached = json.loads(respond(bedrock("chat.cached"), converse_request())[0].body)["usage"]
    assert set(basic) == {"inputTokens", "outputTokens", "totalTokens", "serverToolUsage"}
    assert basic["serverToolUsage"] == {}
    assert (cached["inputTokens"], cached["cacheReadInputTokens"]) == (30, 1280)
    assert cached["cacheWriteInputTokens"] == 0
    # The real service repeats the cache counts under undeclared names (recorded 2026-12-09).
    assert (cached["cacheReadInputTokenCount"], cached["cacheWriteInputTokenCount"]) == (1280, 0)


def test_bedrock_truth_differs_from_openai_only_where_the_provider_does() -> None:
    for scenario_id in SCENARIOS:
        theirs, ours = scenario(scenario_id)["truth"], bedrock(scenario_id)["truth"]
        assert ours["provider"] == "aws.bedrock"
        assert ours["request_model"] == MODEL
        provider_facts = {"provider", "request_model", "response_id", "response_model"}
        same = set(theirs) - provider_facts - {"finish_reasons"}
        assert {k: ours[k] for k in same} == {k: theirs[k] for k in same}
        # Converse reports neither a response id nor the model that answered.
        if "response_id" in theirs:
            assert ours["unreported"] == ["response_id", "response_model"]
        assert set(ours) - {"equivalents", "unreported"} == set(theirs) - {
            "response_id",
            "response_model",
        }


def test_error_scenario_is_a_throttling_exception() -> None:
    reply, _ = respond(bedrock("chat.error"), converse_request(seq=3, call=1))
    assert reply.status == 429
    assert _error_type(reply.headers) == "ThrottlingException"
    assert json.loads(reply.body) == {"message": THROTTLED}
    assert dict(reply.headers)["x-amzn-RequestId"] == "00000000-0000-4000-8000-000000000003"


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_same_input_gives_same_bytes(scenario_id: str) -> None:
    first = respond(bedrock(scenario_id), converse_request())
    second = respond(bedrock(scenario_id), converse_request())
    assert first == second
    assert (
        first[0].body
        == json.dumps(json.loads(first[0].body), sort_keys=True, separators=(",", ":")).encode()
    )


@pytest.mark.parametrize(
    ("req", "status", "violation", "kind"),
    [
        (converse_request(path="/v1/messages"), 404, "unknown_route", "ResourceNotFoundException"),
        (converse_request(method="GET"), 404, "unknown_route", "ResourceNotFoundException"),
        (
            converse_request(b"x" * (MAX_BODY_BYTES + 1)),
            400,
            "body_too_large",
            "ValidationException",
        ),
        (converse_request(seq=2), 400, "too_many_requests", "ValidationException"),
        (converse_request(b"not json"), 400, "invalid_json", "ValidationException"),
        (converse_request(b"[]"), 400, "invalid_json", "ValidationException"),
        (
            converse_request(path="/model/amazon.nova-lite-v1%3A0/converse"),
            400,
            "model_mismatch",
            "ValidationException",
        ),
        (
            converse_request(json.dumps(converse_body(messages=[])).encode()),
            400,
            "missing_messages",
            "ValidationException",
        ),
        (
            converse_request(path=PATH.replace("/converse", "/converse-stream")),
            400,
            "stream_unsupported",
            "ValidationException",
        ),
    ],
)
def test_violations_are_rejected_and_journaled(
    req: Request, status: int, violation: str, kind: str
) -> None:
    reply, entry = respond(bedrock("chat.basic"), req)
    assert reply.status == status
    assert entry["expected"] is False
    assert entry["violation"] == violation
    assert _error_type(reply.headers) == kind
    assert violation in json.loads(reply.body)["message"]


def test_journal_entry_records_the_request_without_secrets() -> None:
    headers = [
        ("Content-Type", "application/json"),
        ("Authorization", f"AWS4-HMAC-SHA256 Credential={SECRET}/20261208/us-east-1/bedrock"),
        ("X-Amz-Date", "20261208T120000Z"),
        ("X-Amz-Security-Token", SECRET),
        ("amz-sdk-invocation-id", "a4b6c1d0-0000-4000-8000-000000000000"),
        ("amz-sdk-request", "attempt=1; max=1"),
        ("User-Agent", "Boto3/1.44.20 md/Botocore#1.44.20"),
        ("traceparent", "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"),
    ]
    body = json.dumps(converse_body()).encode()
    _, entry = respond(bedrock("chat.basic"), converse_request(body, headers=headers))
    facts = entry["request"]
    assert facts["model"] == MODEL
    assert facts["message_count"] == 1
    assert facts["stream"] is False
    assert facts["user_agent"] == "Boto3/1.44.20 md/Botocore#1.44.20"
    assert facts["amz_sdk"] == {"amz-sdk-request": "attempt=1; max=1"}
    assert {"authorization", "x-amz-date", "amz-sdk-invocation-id"} <= set(facts["header_names"])
    line = journal_line(entry)
    assert SECRET.encode() not in line
    assert b"20261208T120000Z" not in line  # the signing time, by name only
    assert b"a4b6c1d0" not in line  # a per-call value, by name only
    assert b"0af7651916cd43dd8448eb211c80319c" not in line


def test_journal_sorts_the_feature_ids_of_the_user_agent() -> None:
    """botocore lists the features a call used (``m/``) from a set, in a per-process order."""
    agents = [
        "Boto3/1.44.20 md/Botocore#1.44.20 m/b,Z,E,N,g cfg/retry-mode#standard",
        "Boto3/1.44.20 md/Botocore#1.44.20 m/g,Z,N,E,b cfg/retry-mode#standard",
    ]
    facts = [
        respond(bedrock("chat.basic"), converse_request(headers=[("User-Agent", agent)]))[1]
        for agent in agents
    ]
    assert {f["request"]["user_agent"] for f in facts} == {
        "Boto3/1.44.20 md/Botocore#1.44.20 m/E,N,Z,b,g cfg/retry-mode#standard"
    }


def test_refuses_a_scenario_for_another_api() -> None:
    with pytest.raises(ValueError, match=API):
        respond(scenario("chat.basic"), converse_request())


# --- the server ---------------------------------------------------------------------------


def _post(url: str, path: str, body: Doc) -> tuple[int, Doc, dict[str, str]]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=5)
    conn.request("POST", path, json.dumps(body).encode(), {"authorization": SECRET})
    response = conn.getresponse()
    result = response.status, json.loads(response.read()), dict(response.getheaders())
    conn.close()
    return result


def test_server_counts_calls_on_any_model_path(tmp_path: Path) -> None:
    """A different model is the script's violation on the served route, so it counts as a call."""
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        probe, _, _ = _post(server.url, "/v1/messages", converse_body())
        other, _, _ = _post(server.url, "/model/other/converse", converse_body())
        status, _, headers = _post(server.url, PATH, converse_body())
    assert (probe, other, status) == (404, 400, 400)
    assert headers["x-amzn-RequestId"] == "00000000-0000-4000-8000-000000000003"
    entries = journal(path)
    assert [e["violation"] for e in entries] == [
        "unknown_route",
        "model_mismatch",
        "too_many_requests",
    ]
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
        assert info["script_sha256"] == script_sha256(bedrock("chat.error"))
        assert info["mock_version"] == canitrace.__version__
        status, body, headers = _post(str(info["url"]), PATH, converse_body())
        assert (status, body) == (429, {"message": THROTTLED})
        assert headers["x-amzn-ErrorType"].startswith("ThrottlingException:")
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=10)
    assert process.returncode == 0, stderr
    assert [e["response"]["status"] for e in journal(path)] == [429]
