"""Fidelity of the Anthropic Messages mock (ADR-0004, ADR-0018).

A: the official Anthropic SDK parses every scenario's reply into the true values.
B: every reply has the structure of the response examples in Anthropic's API reference.
C: every reply has the structure of a recorded response, once a maintainer has recorded them.
"""

import json
from pathlib import Path
from typing import Any, cast

import anthropic
import pytest

from canitrace.mock.anthropic_messages import API, respond
from canitrace.mock.openai_chat import Request
from tests.mock_helpers import SCENARIOS, running, scenario
from tools.record_anthropic import REDACTED, redact

FIXTURES = Path(__file__).parent / "fixtures" / "anthropic"
DOCUMENTED = FIXTURES / "documented"
RECORDED = FIXTURES / "recorded"
MODEL = "mock-chat"
NULLABLE = {
    # "or null" in the API reference (https://platform.claude.com/docs/en/api/messages/create).
    ".container",
    ".diagnostics",
    ".stop_details",
    ".stop_reason",
    ".stop_sequence",
    ".content[].citations",
    ".usage.cache_creation",
    ".usage.cache_creation_input_tokens",
    ".usage.cache_read_input_tokens",
    ".usage.inference_geo",
    ".usage.output_tokens_details",
    ".usage.server_tool_use",
    ".usage.service_tier",
    ".usage.speed",
}
# Documented as "or null", but the real API leaves them out when they are null, as the responses
# recorded 2026-12-08 show; the mock does too. Only the comparison with the documented examples
# (B) accepts their absence; the comparison with recorded responses (C) stays exact.
OMITTED_WHEN_NULL = frozenset({".content[].citations", ".usage.server_tool_use"})


def _scenario(scenario_id: str) -> dict[str, Any]:
    return scenario(scenario_id, API)


def _request() -> Request:
    body = {"model": MODEL, "max_tokens": 64, "messages": [{"role": "user", "content": "Hi."}]}
    return Request(1, "POST", "/v1/messages", [("x-api-key", "test")], json.dumps(body).encode())


def _client(url: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(base_url=url, api_key="test", max_retries=0, timeout=5)


def _create(client: anthropic.Anthropic) -> anthropic.types.Message:
    return client.messages.create(
        model=MODEL, max_tokens=64, messages=[{"role": "user", "content": "Hi."}]
    )


# --- A: the official SDK ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_parses_the_true_values(scenario_id: str, tmp_path: Path) -> None:
    truth = _scenario(scenario_id)["truth"]
    with running(scenario_id, tmp_path / "journal.jsonl", API) as server:
        message = _create(_client(server.url))
    assert message.id == truth["response_id"]
    assert message.model == truth["response_model"]
    assert [message.stop_reason] == truth["finish_reasons"]
    usage = message.usage
    assert usage.output_tokens == truth["output_tokens"]
    assert usage.cache_read_input_tokens == truth.get("cache_read_input_tokens", 0)
    assert usage.cache_creation_input_tokens == 0
    # The conventions' input tokens: Anthropic's input tokens plus cache reads and writes.
    cached = (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    assert usage.input_tokens + cached == truth["input_tokens"]


def test_sdk_raises_rate_limit_error(tmp_path: Path) -> None:
    with running("chat.error", tmp_path / "journal.jsonl", API) as server:
        client = _client(server.url)
        with pytest.raises(anthropic.RateLimitError) as raised:
            _create(client)
    assert raised.value.status_code == 429
    assert raised.value.type == "rate_limit_error"
    assert raised.value.request_id == "req_canitrace_1"


def test_sdk_request_is_journaled_with_its_identity(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        _create(_client(server.url))
    (entry,) = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert entry["expected"] is True
    assert entry["request"]["user_agent"].startswith("Anthropic/Python")
    assert entry["request"]["x_stainless"]["x-stainless-package-version"] == anthropic.__version__
    assert "anthropic-version" in entry["request"]["anthropic"]
    assert b'"test"' not in path.read_bytes()


# --- B: the API reference's examples ------------------------------------------------------


def _same_structure(
    reply: object, example: object, path: str = "", may_omit: frozenset[str] = frozenset()
) -> list[str]:
    """Differences in keys and types; a documented-nullable field may be null on either side,
    and a field in ``may_omit`` may be absent from the reply."""
    if path in NULLABLE and (reply is None or example is None):
        return []
    if isinstance(example, dict) and isinstance(reply, dict):
        theirs = cast(dict[str, object], example)
        ours = cast(dict[str, object], reply)
        problems = [
            f"{path}.{k}: missing"
            for k in sorted(set(theirs) - set(ours))
            if f"{path}.{k}" not in may_omit
        ]
        problems += [f"{path}.{k}: not documented" for k in sorted(set(ours) - set(theirs))]
        for key in sorted(set(theirs) & set(ours)):
            problems += _same_structure(ours[key], theirs[key], f"{path}.{key}", may_omit)
        return problems
    if isinstance(example, list) and isinstance(reply, list):
        items = cast(list[object], example)
        return [
            p
            for r in cast(list[object], reply)
            for p in _same_structure(r, items[0], f"{path}[]", may_omit)
        ]
    reply_type, example_type = type(reply), type(cast(object, example))
    if reply_type is not example_type:
        return [f"{path}: {reply_type.__name__}, documented {example_type.__name__}"]
    return []


def _documented(name: str) -> Any:
    return json.loads((DOCUMENTED / name).read_text("utf-8"))


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_has_the_structure_of_the_documented_example(scenario_id: str) -> None:
    reply, _ = respond(_scenario(scenario_id), _request())
    example = _documented("error.json" if reply.status >= 400 else "message.json")
    assert _same_structure(json.loads(reply.body), example, may_omit=OMITTED_WHEN_NULL) == []


def test_violation_replies_have_the_documented_error_structure() -> None:
    bad = Request(1, "POST", "/v1/messages", [], b"not json")
    reply, entry = respond(_scenario("chat.basic"), bad)
    assert (reply.status, entry["violation"]) == (400, "invalid_json")
    assert _same_structure(json.loads(reply.body), _documented("error.json")) == []


def test_structure_check_catches_a_broken_reply() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    body = json.loads(reply.body)
    del body["usage"]["cache_read_input_tokens"]
    body["usage"]["output_tokens"] = "7"
    assert _same_structure(body, _documented("message.json"), may_omit=OMITTED_WHEN_NULL) == [
        ".usage.cache_read_input_tokens: missing",
        ".usage.output_tokens: str, documented int",
    ]


# --- recording tool -----------------------------------------------------------------------


def test_redact_removes_identifying_and_generated_values() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    original = json.loads(reply.body)
    redacted = redact(original)
    assert redacted["id"] == f"msg_{REDACTED}"
    assert redacted["content"][0]["text"] == REDACTED
    assert redacted["usage"] == original["usage"]
    assert original["id"] != redacted["id"], "redact must not change its input"
    thinking = {"type": "thinking", "thinking": "plan", "signature": "opaque"}
    assert redact({"content": [thinking]})["content"] == [
        {"type": "thinking", "thinking": REDACTED, "signature": REDACTED}
    ]
    error = redact({"type": "error", "error": {"type": "x", "message": "org"}, "request_id": "r"})
    assert error == {
        "type": "error",
        "error": {"type": "x", "message": REDACTED},
        "request_id": f"req_{REDACTED}",
    }


# --- C: recorded responses from the real API (ADR-0004) -----------------------------------


def _recording(scenario_id: str) -> Any:
    path = RECORDED / f"{scenario_id}.v1.json"
    if not path.is_file():
        pytest.skip("no recorded Anthropic responses yet; see tests/fixtures/anthropic/README.md")
    return json.loads(path.read_text("utf-8"))


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_has_the_structure_of_a_recorded_response(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    reply, _ = respond(_scenario(scenario_id), _request())
    assert _same_structure(json.loads(reply.body), recorded["body"]) == []


def test_recorded_input_tokens_leave_out_cached_tokens() -> None:
    # The provider's convention the mock imitates: usage.input_tokens excludes cache reads.
    usage = _recording("chat.cached")["body"]["usage"]
    assert usage["cache_read_input_tokens"] > usage["input_tokens"]
