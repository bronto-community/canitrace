"""Fidelity of the Gemini API generateContent mock (ADR-0004, ADR-0023).

A: the Google GenAI SDK parses every scenario's reply into the true values and raises
   ClientError (429, RESOURCE_EXHAUSTED) for the error scenario.
B: every success has the shape the Gemini API's discovery document gives GenerateContentResponse
   (only described fields, JSON types, formats and enum values as described), and every error is
   Google's JSON error envelope around the discovery document's Status, with the canonical status
   of its HTTP code (AIP-193).
C: every reply has the structure of a recorded response, once a maintainer has recorded them.
"""

# pyright: reportUnknownMemberType=false
# google-genai types generate_content's contents with a type pyright cannot resolve fully.

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from google import genai
from google.genai import errors, types

from canitrace.mock.gemini_generate_content import API, respond
from canitrace.mock.openai_chat import Request
from tests.mock_helpers import SCENARIOS, running, scenario
from tools.record_gemini import REDACTED, redact

FIXTURES = Path(__file__).parent / "fixtures" / "gemini"
RECORDED = FIXTURES / "recorded"
MODEL = "gemini-3.5-flash-lite"
PATH = f"/v1/models/{MODEL}:generateContent"
DISCOVERY: dict[str, Any] = json.loads(
    (FIXTURES / "generate-content.discovery.json").read_text("utf-8")
)
SCHEMAS: dict[str, dict[str, Any]] = DISCOVERY["schemas"]
CANONICAL = {
    400: ("INVALID_ARGUMENT", "FAILED_PRECONDITION", "OUT_OF_RANGE"),
    401: ("UNAUTHENTICATED",),
    403: ("PERMISSION_DENIED",),
    404: ("NOT_FOUND",),
    409: ("ABORTED", "ALREADY_EXISTS"),
    429: ("RESOURCE_EXHAUSTED",),
    499: ("CANCELLED",),
    500: ("INTERNAL", "UNKNOWN", "DATA_LOSS"),
    501: ("NOT_IMPLEMENTED",),
    503: ("UNAVAILABLE",),
    504: ("DEADLINE_EXCEEDED",),
}
"""HTTP status to google.rpc.Code names, as AIP-193 maps them (https://google.aip.dev/193)."""


def _scenario(scenario_id: str) -> dict[str, Any]:
    return scenario(scenario_id, API)


def _request() -> Request:
    body = {"contents": [{"parts": [{"text": "Hi."}], "role": "user"}]}
    return Request(1, "POST", PATH, [("x-goog-api-key", "test")], json.dumps(body).encode())


@contextmanager
def _client(scenario_id: str, tmp_path: Path) -> Generator[genai.Client]:
    with running(scenario_id, tmp_path / "journal.jsonl", API) as server:
        options = types.HttpOptions(
            base_url=server.url, retry_options=types.HttpRetryOptions(attempts=1), timeout=10_000
        )
        client = genai.Client(api_key="test-key", http_options=options)
        try:
            yield client
        finally:
            client.close()


def _generate(client: genai.Client) -> types.GenerateContentResponse:
    return client.models.generate_content(
        model=MODEL,
        contents="Hi.",
        config=types.GenerateContentConfig(max_output_tokens=64),
    )


# --- A: the official SDK ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_parses_the_true_values(scenario_id: str, tmp_path: Path) -> None:
    truth = _scenario(scenario_id)["truth"]
    with _client(scenario_id, tmp_path) as client:
        response = _generate(client)
    assert response.response_id == truth["response_id"]
    assert response.model_version == truth["response_model"]
    (candidate,) = response.candidates or []
    assert candidate.finish_reason is not None
    assert [candidate.finish_reason.value] == truth["finish_reasons"]
    assert response.text == "canitrace mock reply."
    usage = response.usage_metadata
    assert usage is not None
    assert usage.prompt_token_count == truth["input_tokens"]
    assert usage.candidates_token_count == truth["output_tokens"]
    assert usage.cached_content_token_count == truth.get("cache_read_input_tokens")
    assert usage.service_tier == types.ServiceTier.STANDARD


def test_sdk_raises_client_error(tmp_path: Path) -> None:
    with _client("chat.error", tmp_path) as client, pytest.raises(errors.ClientError) as raised:
        _generate(client)
    assert (raised.value.code, raised.value.status) == (429, "RESOURCE_EXHAUSTED")
    assert raised.value.message == "Resource has been exhausted (e.g. check quota)."
    # One attempt: the journal has the one request.
    assert len((tmp_path / "journal.jsonl").read_bytes().splitlines()) == 1


def test_sdk_request_is_journaled_with_its_identity(tmp_path: Path) -> None:
    with _client("chat.basic", tmp_path) as client:
        _generate(client)
    path = tmp_path / "journal.jsonl"
    (entry,) = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert entry["expected"] is True
    assert entry["path"] == PATH
    assert entry["request"]["model"] == MODEL
    assert entry["request"]["client"]["user-agent"].startswith("google-genai-sdk/")
    assert "x-goog-api-key" in entry["request"]["header_names"]
    assert b"test-key" not in path.read_bytes()


# --- B: the discovery document ------------------------------------------------------------


def _json_type_problem(value: object, schema: dict[str, Any], path: str) -> str | None:
    kind, fmt = schema["type"], schema.get("format")
    if kind == "any":
        return None
    if kind == "integer" and fmt in ("int64", "uint64"):
        ok = isinstance(value, str)  # 64-bit integers are strings in Google's JSON mapping
    elif kind == "integer":
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "number":
        ok = isinstance(value, int | float) and not isinstance(value, bool)
    elif kind == "boolean":
        ok = isinstance(value, bool)
    elif kind == "string":
        ok = isinstance(value, str)
    else:
        return f"{path}: the check does not handle {kind}"
    return None if ok else f"{path}: {type(value).__name__}, described {kind}"


def shape_problems(value: object, schema: dict[str, Any], path: str = "") -> list[str]:
    """Differences between a JSON value and a discovery-document schema."""
    if "$ref" in schema:
        return shape_problems(value, SCHEMAS[schema["$ref"]], path)
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return [f"{path}: {type(value).__name__}, described object"]
        found = cast(dict[str, object], value)
        if "additionalProperties" in schema:
            target = cast(dict[str, Any], schema["additionalProperties"])
            return [p for k, v in found.items() for p in shape_problems(v, target, f"{path}.{k}")]
        members = cast(dict[str, dict[str, Any]], schema.get("properties", {}))
        problems = [f"{path}.{k}: not described" for k in sorted(set(found) - set(members))]
        for key in sorted(set(found) & set(members)):
            problems += shape_problems(found[key], members[key], f"{path}.{key}")
        return problems
    if kind == "array":
        if not isinstance(value, list):
            return [f"{path}: {type(value).__name__}, described array"]
        items = cast(list[object], value)
        return [p for item in items for p in shape_problems(item, schema["items"], f"{path}[]")]
    problem = _json_type_problem(value, schema, path)
    if problem:
        return [problem]
    enum = cast(list[str], schema.get("enum", []))
    if enum and value not in enum:
        return [f"{path}: {value!r} is not one of the described values"]
    return []


def error_problems(status: int, body: object) -> list[str]:
    """Differences between an error reply and Google's JSON error envelope (AIP-193)."""
    if not isinstance(body, dict) or set(cast(dict[str, object], body)) != {"error"}:
        return ["not an error envelope"]
    error = cast(dict[str, object], body)["error"]
    if not isinstance(error, dict):
        return [".error: not an object"]
    fields = dict(cast(dict[str, object], error))
    problems = [] if fields.get("code") == status else [f".error.code is not {status}"]
    if fields.get("status") not in CANONICAL.get(status, ()):
        problems.append(f".error.status {fields.get('status')!r} is not canonical for {status}")
    fields.pop("status", None)
    return problems + shape_problems(fields, SCHEMAS["Status"], ".error")


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_has_the_described_shape(scenario_id: str) -> None:
    reply, _ = respond(_scenario(scenario_id), _request())
    body = json.loads(reply.body)
    if reply.status == 200:
        assert shape_problems(body, SCHEMAS["GenerateContentResponse"]) == []
    else:
        assert error_problems(reply.status, body) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (PATH, b"not json"),
        ("/v1/models/other:generateContent", b"{}"),
        ("/v1/messages", b"{}"),
    ],
)
def test_violation_replies_are_google_errors(path: str, body: bytes) -> None:
    reply, entry = respond(_scenario("chat.basic"), Request(1, "POST", path, [], body))
    assert entry["violation"] is not None
    assert error_problems(reply.status, json.loads(reply.body)) == []


def test_shape_check_catches_a_broken_reply() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    body = json.loads(reply.body)
    body["usageMetadata"]["candidatesTokenCount"] = "7"
    body["usageMetadata"]["inputTokens"] = 1
    body["candidates"][0]["finishReason"] = "stop"
    assert shape_problems(body, SCHEMAS["GenerateContentResponse"]) == [
        ".candidates[].finishReason: 'stop' is not one of the described values",
        ".usageMetadata.inputTokens: not described",
        ".usageMetadata.candidatesTokenCount: str, described integer",
    ]
    assert error_problems(429, {"error": {"code": 429, "message": "m", "status": "NOT_FOUND"}})


# --- recording tool -----------------------------------------------------------------------


def test_redact_removes_generated_values() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    original = json.loads(reply.body)
    redacted = redact(original)
    assert redacted["responseId"] == REDACTED
    assert redacted["candidates"][0]["content"]["parts"] == [
        {"text": REDACTED, "thoughtSignature": REDACTED}
    ]
    assert redacted["usageMetadata"] == original["usageMetadata"]
    assert original["responseId"] != REDACTED, "redact must not change its input"
    thought = {"candidates": [{"content": {"parts": [{"thoughtSignature": "abc", "text": "x"}]}}]}
    assert redact(thought)["candidates"][0]["content"]["parts"] == [
        {"thoughtSignature": REDACTED, "text": REDACTED}
    ]
    error = {"error": {"code": 404, "message": "project 123", "status": "NOT_FOUND"}}
    assert redact(error)["error"] == {"code": 404, "message": REDACTED, "status": "NOT_FOUND"}


# --- C: recorded responses from the real API (ADR-0004) -----------------------------------


def _recording(scenario_id: str) -> Any:
    path = RECORDED / f"{scenario_id}.v1.json"
    if not path.is_file():
        pytest.skip("no recorded Gemini responses yet; see tests/fixtures/gemini/README.md")
    return json.loads(path.read_text("utf-8"))


def _structure(value: object) -> object:
    """Keys and JSON types, recursively; a list by its first item."""
    if isinstance(value, dict):
        return {k: _structure(v) for k, v in sorted(cast(dict[str, object], value).items())}
    if isinstance(value, list):
        items = cast(list[object], value)
        return [_structure(items[0])] if items else []
    return type(value).__name__


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_has_the_structure_of_a_recorded_response(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    reply, _ = respond(_scenario(scenario_id), _request())
    assert _structure(json.loads(reply.body)) == _structure(recorded["body"])


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_recorded_responses_have_the_described_shape(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    if recorded["status"] == 200:
        assert shape_problems(recorded["body"], SCHEMAS["GenerateContentResponse"]) == []
        # The header OBI recognises the Gemini API by, which the mock sends on a success.
        assert recorded["service_tier_header"] == "standard"
    else:
        assert error_problems(recorded["status"], recorded["body"]) == []


def test_recorded_prompt_tokens_include_cached_tokens() -> None:
    # The provider's convention the mock imitates: promptTokenCount includes the cached part.
    usage = _recording("chat.cached")["body"]["usageMetadata"]
    assert usage["promptTokenCount"] >= usage["cachedContentTokenCount"] > 0
