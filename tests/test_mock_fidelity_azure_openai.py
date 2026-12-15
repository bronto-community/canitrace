"""Fidelity of the Azure OpenAI chat completions mock (ADR-0004, ADR-0025).

A: the official OpenAI SDK, set up for Azure's v1 API as Microsoft documents it, parses every
   scenario's reply into the true values and raises RateLimitError for the error scenario.
B: every reply validates against Microsoft's published OpenAPI document for the v1 API, and has
   only the fields it describes.
C: replies have the structure of responses recorded from a real Azure OpenAI resource (skipped
   until a maintainer records some).
"""

import json
from pathlib import Path
from typing import Any, cast

import openai
import pytest
from jsonschema import Draft202012Validator
from openai.types.chat import ChatCompletionMessageParam

from canitrace.mock.azure_openai_chat import API, FILTER_CATEGORIES, respond
from tests.mock_helpers import SCENARIOS, SECRET, chat_body, running, scenario
from tests.test_mock_azure_openai import MODEL, azure_request
from tools.record_azure_openai import MISSING_DEPLOYMENT, REDACTED, redact, request_body

FIXTURES = Path(__file__).parent / "fixtures" / "azure-openai"
SCHEMA = json.loads((FIXTURES / "chat-completions.schema.json").read_text("utf-8"))
RECORDED = FIXTURES / "recorded"
MESSAGES: list[ChatCompletionMessageParam] = [{"role": "user", "content": "Hello."}]
Doc = dict[str, Any]


def _client(url: str) -> openai.OpenAI:
    """The client as Microsoft Learn and the SDK's README set it up for Azure's v1 API."""
    return openai.OpenAI(base_url=f"{url}/openai/v1/", api_key=SECRET, max_retries=0, timeout=5)


# --- A: the official SDK ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_parses_the_true_values(scenario_id: str, tmp_path: Path) -> None:
    truth = scenario(scenario_id, API)["truth"]
    with running(scenario_id, tmp_path / "journal.jsonl", API) as server:
        completion = _client(server.url).chat.completions.create(model=MODEL, messages=MESSAGES)
    assert completion.id == truth["response_id"]
    assert completion.model == truth["response_model"]
    assert [c.finish_reason for c in completion.choices] == truth["finish_reasons"]
    assert completion.usage is not None
    assert completion.usage.prompt_tokens == truth["input_tokens"]
    assert completion.usage.completion_tokens == truth["output_tokens"]
    assert completion.usage.prompt_tokens_details is not None
    cached = completion.usage.prompt_tokens_details.cached_tokens
    assert cached == truth.get("cache_read_input_tokens", 0)
    # Azure's additions are kept as extra fields, not dropped.
    filters = {category: {"filtered": False, "severity": "safe"} for category in FILTER_CATEGORIES}
    assert completion.choices[0].model_extra == {"content_filter_results": filters}


def test_sdk_raises_rate_limit_error(tmp_path: Path) -> None:
    with running("chat.error", tmp_path / "journal.jsonl", API) as server:
        client = _client(server.url)
        with pytest.raises(openai.RateLimitError) as raised:
            client.chat.completions.create(model=MODEL, messages=MESSAGES)
    assert raised.value.status_code == 429
    assert raised.value.code == "429"


def test_sdk_request_is_journaled_with_its_identity(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    with running("chat.basic", path, API) as server:
        _client(server.url).chat.completions.create(model=MODEL, messages=MESSAGES)
    (entry,) = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert entry["expected"] is True
    assert entry["path"] == "/openai/v1/chat/completions"
    assert entry["request"]["user_agent"].startswith("OpenAI/Python")
    # The OpenAI client sends the key as a bearer token, by name only in the journal.
    assert "authorization" in entry["request"]["header_names"]
    assert SECRET.encode() not in path.read_bytes()


# --- B: Microsoft's published OpenAPI document --------------------------------------------


def _errors(definition: str | Doc, body: Any) -> list[str]:
    """Validation errors of ``body`` against a root of the extract, or an inline schema."""
    schema = {"$ref": f"#/$defs/{definition}"} if isinstance(definition, str) else definition
    validator = Draft202012Validator({**SCHEMA, **schema})
    return [e.message for e in validator.iter_errors(body)]  # pyright: ignore[reportUnknownMemberType]


def _undescribed(value: object, schema: Doc) -> list[str]:
    """Keys of ``value`` that its schema (following references, allOf and the anyOf branch the
    value validates against) does not describe."""
    while "$ref" in schema or "allOf" in schema or "anyOf" in schema:
        if "anyOf" in schema:
            branches = cast(list[Doc], schema["anyOf"])
            schema = next((b for b in branches if not _errors(b, value)), branches[0])
        elif "$ref" in schema:
            schema = cast(Doc, SCHEMA["$defs"][schema["$ref"].removeprefix("#/$defs/")])
        else:
            merged: Doc = {}
            for part in cast(list[Doc], schema["allOf"]):
                merged.update(part)
            schema = {**{k: v for k, v in schema.items() if k != "allOf"}, **merged}
    if isinstance(value, dict):
        properties = cast(Doc, schema.get("properties", {}))
        found: list[str] = []
        for key, item in cast(Doc, value).items():
            if key not in properties:
                found.append(key)
            else:
                found += [f"{key}.{k}" for k in _undescribed(item, cast(Doc, properties[key]))]
        return found
    if isinstance(value, list) and "items" in schema:
        return [
            k for item in cast(list[object], value) for k in _undescribed(item, schema["items"])
        ]
    return []


PROMPT_CATEGORIES = cast(
    Doc,
    SCHEMA["$defs"]["AzureContentFilterResultForPrompt"]["properties"]["content_filter_results"],
)
"""The categories of a prompt's content filter results. The v1 document types
``prompt_filter_results[].content_filter_results`` as ``AzureContentFilterResultForPrompt``,
which itself has ``prompt_index`` and ``content_filter_results``, so read literally the categories
would sit one level deeper than in Learn's example and in each choice's results. The mock puts
them where Learn shows them, and they are checked against this inner schema (ADR-0025)."""


def _check(status: int, body: Doc) -> list[str]:
    if status >= 400:
        assert set(body) == {"error"}, "Azure's error envelope"
        return _errors("AzureErrorObject", body["error"])
    root = cast(Doc, SCHEMA["$defs"]["AzureCreateChatCompletionResponse"])
    found = _errors("AzureCreateChatCompletionResponse", body)
    prompts = cast(list[Doc], body.get("prompt_filter_results", []))
    rest = {k: v for k, v in body.items() if k != "prompt_filter_results"}
    found += _undescribed(rest, root)
    for prompt in prompts:
        assert set(prompt) == {"prompt_index", "content_filter_results"}
        categories = prompt["content_filter_results"]
        found += _errors(PROMPT_CATEGORIES, categories)
        found += _undescribed(categories, PROMPT_CATEGORIES)
    return found


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_matches_published_schema(scenario_id: str) -> None:
    reply, _ = respond(scenario(scenario_id, API), azure_request())
    assert _check(reply.status, json.loads(reply.body)) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/chat/completions", chat_body(model=MODEL)),
        ("/openai/v1/chat/completions", chat_body(model="other")),
        ("/openai/v1/chat/completions", chat_body(model=MODEL, stream=True)),
    ],
)
def test_violation_replies_match_published_error_schema(path: str, body: Doc) -> None:
    reply, entry = respond(
        scenario("chat.basic", API), azure_request(json.dumps(body).encode(), path=path)
    )
    assert reply.status >= 400
    assert entry["violation"]
    assert _check(reply.status, json.loads(reply.body)) == []


def test_schema_check_rejects_a_broken_reply() -> None:
    reply, _ = respond(scenario("chat.basic", API), azure_request())
    body = json.loads(reply.body)
    assert _check(200, {**body, "service_tier": "default"}) == ["service_tier"]
    del body["choices"]
    assert _check(200, body) != []


# --- recording tool -----------------------------------------------------------------------


def test_recorder_sends_the_subjects_request_shapes() -> None:
    assert request_body("chat.basic", MODEL)["model"] == MODEL
    assert len(request_body("chat.cached", MODEL)["messages"]) == 2
    assert request_body("chat.error", MODEL)["model"] == MISSING_DEPLOYMENT


def test_redact_removes_identifying_and_generated_values() -> None:
    reply, _ = respond(scenario("chat.basic", API), azure_request())
    original = json.loads(reply.body)
    redacted = redact(original)
    assert redacted["id"] == f"chatcmpl-{REDACTED}"
    assert redacted["choices"][0]["message"]["content"] == REDACTED
    assert redacted["prompt_filter_results"] == original["prompt_filter_results"]
    error = redact({"error": {"code": "DeploymentNotFound", "message": "resource x"}})
    assert error == {"error": {"code": "DeploymentNotFound", "message": REDACTED}}


# --- C: recorded responses from the real API (ADR-0004) -----------------------------------


def _recording(scenario_id: str) -> Any:
    path = RECORDED / f"{scenario_id}.v1.json"
    if not path.is_file():
        pytest.skip("no recorded Azure OpenAI responses yet; see tests/fixtures/azure-openai/")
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
    reply, _ = respond(scenario(scenario_id, API), azure_request())
    assert _structure(json.loads(reply.body)) == _structure(recorded["body"])


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_recorded_responses_match_published_schema(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    assert _check(recorded["status"], recorded["body"]) == []
