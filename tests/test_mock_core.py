import hashlib
import json

import pytest

from canitrace.documents import digest
from canitrace.mock.openai_chat import (
    CONTENT,
    CREATED,
    MAX_BODY_BYTES,
    Request,
    journal_line,
    respond,
    script_sha256,
)
from tests.mock_helpers import SCENARIOS, SECRET, chat_body, request, scenario


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_scripted_request_is_expected(scenario_id: str) -> None:
    reply, entry = respond(scenario(scenario_id), request())
    assert entry["expected"] is True
    assert entry["violation"] is None
    assert reply.status == (429 if scenario_id == "chat.error" else 200)
    # The real API's openai-* headers on every reply, as OBI recognises OpenAI by them.
    assert dict(reply.headers) == {
        "content-type": "application/json",
        "openai-processing-ms": "1",
        "openai-version": "2020-10-01",
        "x-request-id": "req_canitrace_1",
    }


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_success_body_serves_the_truth(scenario_id: str) -> None:
    truth = scenario(scenario_id)["truth"]
    reply, _ = respond(scenario(scenario_id), request())
    body = json.loads(reply.body)
    assert body == {
        "id": truth["response_id"],
        "object": "chat.completion",
        "created": CREATED,
        "model": truth["response_model"],
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": CONTENT,
                    "refusal": None,
                    "annotations": [],
                },
                "logprobs": None,
                "finish_reason": truth["finish_reasons"][0],
            }
        ],
        "usage": {
            "prompt_tokens": truth["input_tokens"],
            "completion_tokens": truth["output_tokens"],
            "total_tokens": truth["input_tokens"] + truth["output_tokens"],
            "prompt_tokens_details": {
                "cached_tokens": truth.get("cache_read_input_tokens", 0),
                "audio_tokens": 0,
            },
            "completion_tokens_details": {
                "reasoning_tokens": 0,
                "audio_tokens": 0,
                "accepted_prediction_tokens": 0,
                "rejected_prediction_tokens": 0,
            },
        },
        "service_tier": "default",
        "system_fingerprint": "fp_canitrace",
    }


def test_cached_scenario_reports_cached_tokens() -> None:
    reply, _ = respond(scenario("chat.cached"), request())
    assert json.loads(reply.body)["usage"]["prompt_tokens_details"]["cached_tokens"] == 1280


def test_error_scenario_is_a_rate_limit() -> None:
    reply, entry = respond(scenario("chat.error"), request())
    assert reply.status == 429
    assert json.loads(reply.body) == {
        "error": {
            "message": "Rate limit reached (canitrace mock).",
            "type": "requests",
            "param": None,
            "code": "rate_limit_exceeded",
        }
    }
    assert entry["expected"] is True


def test_bodies_are_sorted_compact_json() -> None:
    reply, _ = respond(scenario("chat.basic"), request())
    parsed = json.loads(reply.body)
    assert reply.body == json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode()


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_same_input_gives_same_bytes(scenario_id: str) -> None:
    first_reply, first_entry = respond(scenario(scenario_id), request(seq=1))
    second_reply, second_entry = respond(scenario(scenario_id), request(seq=1))
    assert first_reply == second_reply
    assert journal_line(first_entry) == journal_line(second_entry)


def test_x_request_id_follows_seq() -> None:
    reply, entry = respond(scenario("chat.basic"), request(seq=7))
    assert dict(reply.headers)["x-request-id"] == "req_canitrace_7"
    assert entry["seq"] == 7


VIOLATIONS = [
    # (request, status, violation, param)
    (request(path="/v1/completions"), 404, "unknown_route", None),
    (request(method="GET"), 404, "unknown_route", None),
    (Request(1, "POST", "/v1/chat/completions", [], None), 413, "body_too_large", None),
    (request(b" " * (MAX_BODY_BYTES + 1)), 413, "body_too_large", None),
    (request(seq=2), 400, "too_many_requests", None),
    (request(b"not json"), 400, "invalid_json", None),
    (request(b"[1, 2]"), 400, "invalid_json", None),
    (request(b"\xff\xfe"), 400, "invalid_json", None),
    (request(json.dumps(chat_body(model="other")).encode()), 400, "model_mismatch", "model"),
    (request(json.dumps({"model": "mock-chat"}).encode()), 400, "missing_messages", "messages"),
    (request(json.dumps(chat_body(messages=[])).encode()), 400, "missing_messages", "messages"),
    (request(json.dumps(chat_body(stream=True)).encode()), 400, "stream_unsupported", "stream"),
]


@pytest.mark.parametrize("scenario_id", SCENARIOS)
@pytest.mark.parametrize(("req", "status", "violation", "param"), VIOLATIONS)
def test_violations_are_rejected_and_journaled(
    scenario_id: str, req: Request, status: int, violation: str, param: str | None
) -> None:
    reply, entry = respond(scenario(scenario_id), req)
    assert reply.status == status
    error = json.loads(reply.body)["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] == param
    assert set(error) == {"message", "type", "param", "code"}
    assert entry["expected"] is False
    assert entry["violation"] == violation
    assert entry["response"]["status"] == status


def test_stream_false_is_allowed() -> None:
    _, entry = respond(
        scenario("chat.basic"), request(json.dumps(chat_body(stream=False)).encode())
    )
    assert entry["expected"] is True
    assert entry["request"]["stream"] is False


def test_query_string_is_not_part_of_the_route() -> None:
    _, entry = respond(scenario("chat.basic"), request(path="/v1/chat/completions?x=1"))
    assert entry["violation"] == "unknown_route"  # the server strips queries before the core


def test_journal_entry_records_the_request() -> None:
    body = json.dumps(chat_body()).encode()
    headers = [
        ("User-Agent", "OpenAI/Python 9.9.9"),
        ("X-Stainless-Lang", "python"),
        ("X-Stainless-Retry-Count", "0"),
        ("Content-Type", "application/json"),
        ("Authorization", f"Bearer {SECRET}"),
        ("api-key", SECRET),
        ("Cookie", f"session={SECRET}"),
        ("OpenAI-Organization", SECRET),
    ]
    reply, entry = respond(scenario("chat.basic"), request(body, headers=headers))
    assert entry == {
        "seq": 1,
        "method": "POST",
        "path": "/v1/chat/completions",
        "request": {
            "sha256": hashlib.sha256(body).hexdigest(),
            "model": "mock-chat",
            "message_count": 1,
            "stream": None,
            "header_names": [
                "api-key",
                "authorization",
                "content-type",
                "cookie",
                "openai-organization",
                "user-agent",
                "x-stainless-lang",
                "x-stainless-retry-count",
            ],
            "propagation_headers": {"baggage": 0, "traceparent": 0, "tracestate": 0},
            "user_agent": "OpenAI/Python 9.9.9",
            "x_stainless": {"x-stainless-lang": "python", "x-stainless-retry-count": "0"},
        },
        "response": {"status": 200, "sha256": hashlib.sha256(reply.body).hexdigest()},
        "expected": True,
        "violation": None,
    }
    assert SECRET.encode() not in journal_line(entry)


def test_journal_counts_propagation_headers_never_their_values() -> None:
    """Two traceparent headers on one request are a duplicate (ADR-0031); the journal counts
    them, by any capitalisation, and keeps no value."""
    headers = [
        ("traceparent", "00-5b8efff798038103d269b633813fc60c-eee19b7ec3c1b174-01"),
        ("Traceparent", "00-5b8efff798038103d269b633813fc60c-eee19b7ec3c1b175-01"),
        ("baggage", "k=v"),
    ]
    _, entry = respond(scenario("chat.basic"), request(headers=headers))
    assert entry["request"]["propagation_headers"] == {
        "baggage": 1,
        "traceparent": 2,
        "tracestate": 0,
    }
    assert b"eee19b7ec3c1b174" not in journal_line(entry)


def test_journal_line_is_one_canonical_line() -> None:
    _, entry = respond(scenario("chat.basic"), request())
    line = journal_line(entry)
    assert line.endswith(b"\n")
    assert line.count(b"\n") == 1
    assert line == json.dumps(entry, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def test_oversized_request_has_no_body_facts() -> None:
    _, entry = respond(scenario("chat.basic"), Request(1, "POST", "/v1/chat/completions", [], None))
    assert entry["request"]["sha256"] is None
    assert entry["request"]["model"] is None


def test_script_digest_is_scenario_digest() -> None:
    doc = scenario("chat.basic")
    assert script_sha256(doc) == digest(doc)


def test_refuses_a_scenario_for_another_api() -> None:
    other = dict(scenario("chat.basic"), api="other.api")
    with pytest.raises(ValueError, match="does not speak"):
        respond(other, request())
