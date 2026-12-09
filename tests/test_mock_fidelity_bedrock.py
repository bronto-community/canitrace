"""Fidelity of the Amazon Bedrock Converse mock (ADR-0004, ADR-0022).

A: the AWS SDK for Python (boto3) parses every scenario's reply into the true values and raises
   ThrottlingException for the error scenario.
B: every reply has the shape the Bedrock Runtime service model (shipped in botocore) gives the
   Converse output or the error: only modelled members, required members present, JSON types
   and enum values as modelled.
C: every reply has the structure of a recorded response, once a maintainer has recorded them.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# boto3 and botocore ship no type information; their values are typed Any where they enter.

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.loaders import Loader

from canitrace.mock.bedrock_converse import API, respond
from canitrace.mock.openai_chat import Request
from tests.mock_helpers import SCENARIOS, running, scenario
from tools.record_bedrock import REDACTED, redact

FIXTURES = Path(__file__).parent / "fixtures" / "bedrock"
RECORDED = FIXTURES / "recorded"
MODEL = "amazon.nova-micro-v1:0"
PATH = "/model/amazon.nova-micro-v1%3A0/converse"
SERVICE: dict[str, Any] = Loader().load_service_model("bedrock-runtime", "service-2")
"""The service model botocore ships (botocore/data/bedrock-runtime/<version>/service-2.json),
the machine-readable description of the API."""
SHAPES: dict[str, dict[str, Any]] = SERVICE["shapes"]
CONVERSE: dict[str, Any] = SERVICE["operations"]["Converse"]
UNDECLARED: dict[str, frozenset[str]] = {
    "TokenUsage": frozenset(
        {"serverToolUsage", "cacheReadInputTokenCount", "cacheWriteInputTokenCount"}
    ),
}
"""Members the real service sends that the service model does not declare, per shape, as the
recorded responses show them (recorded/, 2026-12-09, ADR-0022). The mock serves them; botocore
drops them when it parses. Only these are accepted, and only with the JSON types recorded."""
_UNDECLARED_TYPES: dict[str, type] = {
    "serverToolUsage": dict,
    "cacheReadInputTokenCount": int,
    "cacheWriteInputTokenCount": int,
}


def _scenario(scenario_id: str) -> dict[str, Any]:
    return scenario(scenario_id, API)


def _request() -> Request:
    body = {"messages": [{"role": "user", "content": [{"text": "Hi."}]}]}
    return Request(1, "POST", PATH, [("authorization", "test")], json.dumps(body).encode())


@contextmanager
def _client(scenario_id: str, tmp_path: Path) -> Generator[Any]:
    with running(scenario_id, tmp_path / "journal.jsonl", API) as server:
        yield boto3.client(
            "bedrock-runtime",
            endpoint_url=server.url,
            region_name="us-east-1",
            aws_access_key_id="AKIDTEST",
            aws_secret_access_key="test",  # noqa: S106 (a dummy, the mock checks no signature)
            config=Config(retries={"mode": "standard", "total_max_attempts": 1}),
        )


def _converse(client: Any) -> dict[str, Any]:
    return client.converse(
        modelId=MODEL,
        messages=[{"role": "user", "content": [{"text": "Hi."}]}],
        inferenceConfig={"maxTokens": 64},
    )


# --- A: the official SDK ------------------------------------------------------------------


@pytest.mark.parametrize("scenario_id", ["chat.basic", "chat.cached"])
def test_sdk_parses_the_true_values(scenario_id: str, tmp_path: Path) -> None:
    truth = _scenario(scenario_id)["truth"]
    with _client(scenario_id, tmp_path) as client:
        response = _converse(client)
    assert [response["stopReason"]] == truth["finish_reasons"]
    usage = response["usage"]
    assert usage["outputTokens"] == truth["output_tokens"]
    assert usage.get("cacheReadInputTokens", 0) == truth.get("cache_read_input_tokens", 0)
    # The conventions' input tokens: Bedrock's input tokens plus cache reads and writes.
    cached = usage.get("cacheReadInputTokens", 0) + usage.get("cacheWriteInputTokens", 0)
    assert usage["inputTokens"] + cached == truth["input_tokens"]
    assert response["ResponseMetadata"]["RequestId"] == "00000000-0000-4000-8000-000000000001"


def test_sdk_raises_throttling_exception(tmp_path: Path) -> None:
    with _client("chat.error", tmp_path) as client:
        throttled = client.exceptions.ThrottlingException
        with pytest.raises(throttled) as raised:
            _converse(client)
    error = cast(ClientError, raised.value)
    assert error.response["Error"]["Code"] == "ThrottlingException"
    assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 429
    assert error.response["ResponseMetadata"]["RetryAttempts"] == 0


def test_sdk_request_is_journaled_with_its_identity(tmp_path: Path) -> None:
    with _client("chat.basic", tmp_path) as client:
        _converse(client)
    path = tmp_path / "journal.jsonl"
    (entry,) = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert entry["expected"] is True
    assert entry["path"] == PATH
    assert entry["request"]["model"] == MODEL
    assert entry["request"]["user_agent"].startswith(f"Boto3/{boto3.__version__} ")
    assert entry["request"]["amz_sdk"] == {"amz-sdk-request": "attempt=1; max=1"}
    assert "authorization" in entry["request"]["header_names"]
    assert b"AKIDTEST" not in path.read_bytes()


# --- B: the service model -----------------------------------------------------------------


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "long": (int,),
    "boolean": (bool,),
    "double": (int, float),
    "float": (int, float),
}


def shape_problems(value: object, name: str, path: str = "") -> list[str]:
    """Differences between a JSON value and a shape of the rest-json service model."""
    shape = SHAPES[name]
    kind = shape["type"]
    if kind == "structure" and shape.get("document"):
        return []
    if kind == "structure":
        if not isinstance(value, dict):
            return [f"{path}: {type(value).__name__}, modelled structure"]
        found = cast(dict[str, object], value)
        members = cast(dict[str, dict[str, str]], shape["members"])
        undeclared = UNDECLARED.get(name, frozenset())
        problems = [
            f"{path}.{k}: not modelled"
            for k in sorted(set(found) - set(members))
            if k not in undeclared
        ]
        problems += [
            f"{path}.{k}: {type(found[k]).__name__}, recorded {_UNDECLARED_TYPES[k].__name__}"
            for k in sorted(set(found) & undeclared)
            if type(found[k]) is not _UNDECLARED_TYPES[k]
        ]
        problems += [f"{path}.{k}: missing" for k in shape.get("required", []) if k not in found]
        if shape.get("union") and len(found) != 1:
            problems.append(f"{path}: a union with {len(found)} members")
        for key in sorted(set(found) & set(members)):
            problems += shape_problems(found[key], members[key]["shape"], f"{path}.{key}")
        return problems
    if kind == "list":
        if not isinstance(value, list):
            return [f"{path}: {type(value).__name__}, modelled list"]
        items = cast(list[object], value)
        member = shape["member"]["shape"]
        return [p for item in items for p in shape_problems(item, member, f"{path}[]")]
    if kind == "map":
        if not isinstance(value, dict):
            return [f"{path}: {type(value).__name__}, modelled map"]
        entries = cast(dict[str, object], value)
        target = shape["value"]["shape"]
        return [p for k, v in entries.items() for p in shape_problems(v, target, f"{path}.{k}")]
    if kind not in _JSON_TYPES:
        return [f"{path}: the check does not handle {kind}"]
    if not isinstance(value, _JSON_TYPES[kind]) or (kind != "boolean" and isinstance(value, bool)):
        return [f"{path}: {type(value).__name__}, modelled {kind}"]
    enum = cast(list[str], shape.get("enum", []))
    if enum and value not in enum:
        return [f"{path}: {value!r} is not one of the modelled values"]
    return []


def _reply_shape(status: int, headers: dict[str, str]) -> str:
    """The shape a reply must have: Converse's output, or the error its header names, which
    must be one Converse can raise with that status."""
    if status == 200:
        return CONVERSE["output"]["shape"]
    kind = headers["x-amzn-ErrorType"].split(":", 1)[0]
    assert kind in [e["shape"] for e in CONVERSE["errors"]], kind
    assert SHAPES[kind]["error"]["httpStatusCode"] == status, kind
    return kind


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_reply_has_the_modelled_shape(scenario_id: str) -> None:
    reply, _ = respond(_scenario(scenario_id), _request())
    shape = _reply_shape(reply.status, dict(reply.headers))
    assert shape_problems(json.loads(reply.body), shape) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (PATH, b"not json"),
        ("/model/other/converse", b"{}"),
        ("/v1/messages", b"{}"),
    ],
)
def test_violation_replies_are_modelled_errors(path: str, body: bytes) -> None:
    reply, entry = respond(_scenario("chat.basic"), Request(1, "POST", path, [], body))
    assert entry["violation"] is not None
    shape = _reply_shape(reply.status, dict(reply.headers))
    assert shape_problems(json.loads(reply.body), shape) == []


def test_shape_check_catches_a_broken_reply() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    body = json.loads(reply.body)
    del body["usage"]["totalTokens"]
    body["usage"]["outputTokens"] = "7"
    body["usage"]["serverToolUsage"] = []
    body["usage"]["serverToolUse"] = {}
    body["stopReason"] = "stop"
    shape = _reply_shape(200, {})
    assert shape_problems(body, shape) == [
        ".stopReason: 'stop' is not one of the modelled values",
        ".usage.serverToolUse: not modelled",
        ".usage.serverToolUsage: list, recorded dict",
        ".usage.totalTokens: missing",
        ".usage.outputTokens: str, modelled integer",
    ]


# --- recording tool -----------------------------------------------------------------------


def test_redact_removes_generated_values() -> None:
    reply, _ = respond(_scenario("chat.basic"), _request())
    original = json.loads(reply.body)
    redacted = redact(original)
    assert redacted["output"]["message"]["content"] == [{"text": REDACTED}]
    assert redacted["usage"] == original["usage"]
    assert original["output"] != redacted["output"], "redact must not change its input"
    reasoning = {"reasoningContent": {"reasoningText": {"text": "plan"}}}
    message = {"output": {"message": {"role": "assistant", "content": [reasoning]}}}
    assert redact(message)["output"]["message"]["content"] == [
        {"reasoningContent": {"reasoningText": REDACTED}}
    ]
    assert redact({"message": "account 123456789012"}) == {"message": REDACTED}


# --- C: recorded responses from the real API (ADR-0004) -----------------------------------


def _recording(scenario_id: str) -> Any:
    path = RECORDED / f"{scenario_id}.v1.json"
    if not path.is_file():
        pytest.skip("no recorded Bedrock responses yet; see tests/fixtures/bedrock/README.md")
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
def test_recorded_responses_have_the_modelled_shape(scenario_id: str) -> None:
    recorded = _recording(scenario_id)
    # A recorded error's x-amzn-ErrorType value is kept from the second recording on; the first
    # has only its name. ValidationException is the one Converse error with status 400.
    status = recorded["status"]
    kinds = [e["shape"] for e in CONVERSE["errors"]]
    by_status = [k for k in kinds if SHAPES[k]["error"]["httpStatusCode"] == status]
    kind = recorded.get("error_type") or (by_status[0] if len(by_status) == 1 else None)
    shape = CONVERSE["output"]["shape"] if status == 200 else kind
    assert shape is not None
    assert shape_problems(recorded["body"], shape) == []


def test_recorded_total_tokens_include_cached_tokens() -> None:
    usage = _recording("chat.cached")["body"]["usage"]
    cached = usage["cacheReadInputTokens"] + usage["cacheWriteInputTokens"]
    assert usage["totalTokens"] == usage["inputTokens"] + cached + usage["outputTokens"]


def test_recorded_input_tokens_leave_out_cached_tokens() -> None:
    # The provider's convention the mock imitates: usage.inputTokens excludes cache reads.
    usage = _recording("chat.cached")["body"]["usage"]
    assert usage["cacheReadInputTokens"] > usage["inputTokens"]
