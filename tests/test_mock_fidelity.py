"""Fidelity of the OpenAI Chat Completions mock (ADR-0004, ADR-0011).

A: the official OpenAI SDK parses every scenario's reply into the true values.
B: every reply body validates against OpenAI's published response schemas.
"""

import json
from pathlib import Path
from typing import Any, cast

import openai
import pytest
from jsonschema import Draft202012Validator
from openai.types.chat import ChatCompletionMessageParam

from canitrace.mock.openai_chat import respond
from tests.mock_helpers import chat_body, request, running, scenario
from tools.record_openai import REDACTED, redact

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "openai" / "chat-completions.schema.json").read_text(
        "utf-8"
    )
)
SCENARIOS = ("chat.basic", "chat.cached", "chat.error")


MODEL = "mock-chat"
MESSAGES: list[ChatCompletionMessageParam] = [{"role": "user", "content": "Hello."}]


def _client(url: str) -> openai.OpenAI:
    return openai.OpenAI(base_url=f"{url}/v1", api_key="test", max_retries=0, timeout=5)


# --- A: the official SDK ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_parses_the_true_values(scenario_id: str, tmp_path: Path) -> None:
    truth = scenario(scenario_id)["truth"]
    with running(scenario_id, tmp_path / "journal.jsonl") as server:
        completion = _client(server.url).chat.completions.create(model=MODEL, messages=MESSAGES)
    assert completion.id == truth["response_id"]
    assert completion.model == truth["response_model"]
    assert [c.finish_reason for c in completion.choices] == truth["finish_reasons"]
    assert completion.usage is not None
    assert completion.usage.prompt_tokens == truth["input_tokens"]
    assert completion.usage.completion_tokens == truth["output_tokens"]
    assert completion.usage.total_tokens == truth["input_tokens"] + truth["output_tokens"]
    assert completion.usage.prompt_tokens_details is not None
    cached = completion.usage.prompt_tokens_details.cached_tokens
    assert cached == truth.get("cache_read_input_tokens", 0)


def test_sdk_raises_rate_limit_error(tmp_path: Path) -> None:
    with running("chat.error", tmp_path / "journal.jsonl") as server:
        client = _client(server.url)
        with pytest.raises(openai.RateLimitError) as raised:
            client.chat.completions.create(model=MODEL, messages=MESSAGES)
    assert raised.value.status_code == 429
    assert raised.value.code == "rate_limit_exceeded"


def test_sdk_request_is_journaled_with_its_identity(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path) as server:
        _client(server.url).chat.completions.create(model=MODEL, messages=MESSAGES)
    (entry,) = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert entry["expected"] is True
    assert entry["request"]["user_agent"].startswith("OpenAI/Python")
    assert "test" not in json.dumps(entry["request"]["header_names"])
    assert all(not v.endswith("test") for v in entry["request"].values() if isinstance(v, str))


# --- B: OpenAI's published schemas --------------------------------------------------------


def _validator(definition: str) -> Draft202012Validator:
    return Draft202012Validator({**SCHEMA, "$ref": f"#/$defs/{definition}"})


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_matches_published_schema(scenario_id: str) -> None:
    reply, _ = respond(scenario(scenario_id), request())
    body: Any = json.loads(reply.body)
    definition = "ErrorResponse" if reply.status >= 400 else "CreateChatCompletionResponse"
    errors = [e.message for e in _validator(definition).iter_errors(body)]  # pyright: ignore[reportUnknownMemberType]
    assert errors == []


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps(chat_body(model="other")).encode(),
        json.dumps(chat_body(stream="yes")).encode(),
    ],
)
def test_violation_replies_match_published_error_schema(body: bytes) -> None:
    reply, entry = respond(scenario("chat.basic"), request(body))
    assert reply.status == 400
    assert entry["violation"]
    errors = [e.message for e in _validator("ErrorResponse").iter_errors(json.loads(reply.body))]  # pyright: ignore[reportUnknownMemberType]
    assert errors == []


def test_schema_extract_rejects_a_broken_reply() -> None:
    reply, _ = respond(scenario("chat.basic"), request())
    body = json.loads(reply.body)
    del body["choices"]
    assert not _validator("CreateChatCompletionResponse").is_valid(body)  # pyright: ignore[reportUnknownMemberType]


# --- recording tool -----------------------------------------------------------------------


def test_redact_removes_identifying_and_generated_values() -> None:
    reply, _ = respond(scenario("chat.basic"), request())
    original = json.loads(reply.body)
    redacted = redact(original)
    assert redacted["id"] == f"chatcmpl-{REDACTED}"
    assert redacted["created"] == 0
    assert redacted["system_fingerprint"] == f"fp_{REDACTED}"
    assert redacted["choices"][0]["message"]["content"] == REDACTED
    assert redacted["usage"] == original["usage"]
    assert original["id"] != redacted["id"], "redact must not change its input"
    error = redact({"error": {"message": "secret detail", "code": "x"}})
    assert error == {"error": {"message": REDACTED, "code": "x"}}


# --- recorded responses from the real API (ADR-0004) --------------------------------------

RECORDED = Path(__file__).parent / "fixtures" / "openai" / "recorded"


def _shape(value: object) -> object:
    """The structure of a JSON value: keys and value types, not the values themselves."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(cast(dict[str, object], value).items())}
    if isinstance(value, list):
        return [_shape(v) for v in cast(list[object], value)]
    return type(value).__name__


def _recording(scenario_id: str) -> Any:
    return json.loads((RECORDED / f"{scenario_id}.v1.json").read_text("utf-8"))


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_reply_has_the_shape_of_a_recorded_response(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    reply, _ = respond(scenario(scenario_id), request())
    assert (reply.status, recorded["status"]) == (200, 200)
    assert _shape(json.loads(reply.body)) == _shape(recorded["body"])


def test_error_reply_has_the_envelope_of_a_recorded_error() -> None:
    # The recording is a 404 for an unknown model, not a 429: a real rate limit cannot be
    # triggered on purpose. It still pins the error envelope the mock's 429 imitates.
    recorded = _recording("chat.error")
    reply, _ = respond(scenario("chat.error"), request())
    assert (reply.status, recorded["status"]) == (429, 404)
    assert _shape(json.loads(reply.body)) == _shape(recorded["body"])


def test_recorded_cached_tokens_are_part_of_prompt_tokens() -> None:
    # The convention chat.cached and the rubric's usage.input_tokens check rely on.
    usage = _recording("chat.cached")["body"]["usage"]
    assert 0 < usage["prompt_tokens_details"]["cached_tokens"] < usage["prompt_tokens"]
    truth = scenario("chat.cached")["truth"]
    assert 0 < truth["cache_read_input_tokens"] < truth["input_tokens"]


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_recordings_match_published_schema(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    definition = "ErrorResponse" if recorded["status"] >= 400 else "CreateChatCompletionResponse"
    errors = [e.message for e in _validator(definition).iter_errors(recorded["body"])]  # pyright: ignore[reportUnknownMemberType]
    assert errors == []
