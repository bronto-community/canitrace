"""Pure core of the Azure OpenAI chat completions mock (ADR-0004, ADR-0025).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes. The request and
reply types, the body limit and the journal format are the OpenAI mock's (ADR-0011).

Azure OpenAI's v1 API (``https://<resource>.openai.azure.com/openai/v1/``) speaks OpenAI's chat
completions protocol under the prefix ``/openai/v1`` and answers with Azure's additions: content
filter results for the prompt (``prompt_filter_results``) and for each choice
(``content_filter_results``), and an ``apim-request-id`` header. The shapes are those of
Microsoft's published OpenAPI document for the v1 API, which fidelity B checks against
(``tests/fixtures/azure-openai/``). The request's ``model`` is the name of a deployment; the
reply's ``model`` names the model and version that answered.
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any, cast

from canitrace.mock import script
from canitrace.mock.openai_chat import (
    MAX_BODY_BYTES,
    Reply,
    Request,
    assistant_message,
    declared_tools,
    tool_results,
)

Doc = dict[str, Any]

API = "azure.ai.openai.chat_completions"
ROUTE = ("POST", "/openai/v1/chat/completions")
CREATED = 1796634000
CONTENT = "canitrace mock reply."
FINGERPRINT = "fp_canitrace"
CONTENT_TYPE = "application/json"
FILTER_CATEGORIES = ("hate", "self_harm", "sexual", "violence")
"""The content filter categories a default deployment reports for the prompt and each choice,
each as ``{"filtered": false, "severity": "safe"}`` for harmless text (Microsoft Learn's chat
completions example, ADR-0025)."""
PROMPT_DETECTIONS = ("indirect_attack", "jailbreak")
"""Detections the v1 document requires in a prompt's content filter results (prompt shields),
each as ``{"filtered": false, "detected": false}``. Learn's example does not show them; the
mock follows the document until a recording says otherwise (ADR-0025)."""
RATE_LIMITED = "Requests have exceeded the rate limit of your deployment (canitrace mock)."
# Header values the journal keeps, as for OpenAI (ADR-0011): the same SDK sends them. The key
# (``authorization`` as the OpenAI client sends it, or ``api-key``) is recorded by name only.
KEPT_HEADER = "user-agent"
KEPT_PREFIX = "x-stainless-"
_MAX_VALUE = 512


def request_id(request: Request) -> str:
    """A fixed, UUID-shaped ``apim-request-id`` per sequence number, the request id the v1 API
    documents on every reply."""
    return f"00000000-0000-4000-8000-{request.seq:012d}"


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _error(code: str, message: str, param: str | None = None) -> bytes:
    """Azure OpenAI's error envelope: ``{"error": {...}}`` around the v1 document's error object
    (``code`` and ``message`` required, ``param`` and ``type`` optional), as the GA inference
    document of 2024-10-21 wraps it in ``errorResponse`` and the OpenAI SDK reads it."""
    error: Doc = {"code": code, "message": message}
    if param is not None:
        error.update({"param": param, "type": "invalid_request_error"})
    return _dumps({"error": error})


def _filters() -> Doc:
    return {category: {"filtered": False, "severity": "safe"} for category in FILTER_CATEGORIES}


def _prompt_filters() -> Doc:
    detections = {name: {"filtered": False, "detected": False} for name in PROMPT_DETECTIONS}
    return {**_filters(), **detections}


def _success(truth: Doc) -> bytes:
    prompt, completion = truth["input_tokens"], truth["output_tokens"]
    return _dumps(
        {
            "id": truth["response_id"],
            "object": "chat.completion",
            "created": CREATED,
            "model": truth["response_model"],
            "choices": [
                {
                    "index": 0,
                    "message": assistant_message(truth),
                    "logprobs": None,
                    "finish_reason": truth["finish_reasons"][0],
                    "content_filter_results": _filters(),
                }
            ],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": prompt + completion,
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
            "prompt_filter_results": [
                {"prompt_index": 0, "content_filter_results": _prompt_filters()}
            ],
            "system_fingerprint": FINGERPRINT,
        }
    )


def _clip(value: str) -> str:
    return value[:_MAX_VALUE]


def _header_facts(headers: Sequence[tuple[str, str]]) -> Doc:
    names = sorted({name.lower() for name, _ in headers})
    user_agent: str | None = None
    stainless: dict[str, str] = {}
    for name, value in headers:
        lower = name.lower()
        if lower == KEPT_HEADER and user_agent is None:
            user_agent = _clip(value)
        elif lower.startswith(KEPT_PREFIX) and lower not in stainless:
            stainless[lower] = _clip(value)
    return {
        "header_names": names,
        "propagation_headers": script.propagation_counts(headers),
        "user_agent": user_agent,
        "x_stainless": stainless,
    }


def _parse(body: bytes) -> Doc | None:
    try:
        parsed: object = json.loads(body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return cast(Doc, parsed) if isinstance(parsed, dict) else None


def _check(truth: Doc, request: Request, parsed: Doc | None) -> tuple[int, str, bytes] | None:
    """The first way the request breaks the script, as (status, violation, body), or None."""
    if (request.method, request.path) != ROUTE:
        message = f"Resource not found: {request.method} {request.path} (canitrace mock)."
        return 404, "unknown_route", _error("404", message)
    if request.body is None or len(request.body) > MAX_BODY_BYTES:
        message = f"Request body larger than {MAX_BODY_BYTES} bytes (canitrace mock)."
        return 413, "body_too_large", _error("request_too_large", message)
    body = parsed or {}
    messages = body.get("messages")
    checks: list[tuple[bool, int, str, str, str | None]] = [
        (
            (request.call or request.seq) > truth["calls"],
            400,
            "too_many_requests",
            "More requests than scripted.",
            None,
        ),
        (parsed is None, 400, "invalid_json", "The body is not a JSON object.", None),
        (
            body.get("model") != truth["request_model"],
            404,
            "model_mismatch",
            "The API deployment for this resource does not exist.",
            "model",
        ),
        (
            not isinstance(messages, list) or not messages,
            400,
            "missing_messages",
            "No messages.",
            "messages",
        ),
        (
            body.get("stream") not in (None, False),
            400,
            "stream_unsupported",
            "No streaming.",
            "stream",
        ),
    ]
    call = request.call or request.seq
    tools = script.tool_violation(truth, call, declared_tools(body), tool_results(body), False)
    if tools is not None:
        violation, text = tools
        param = "tools" if violation == "tools_missing" else "messages"
        checks.append((True, 400, violation, text, param))
    for broken, status, violation, text, param in checks:
        if broken:
            message = f"{text} (canitrace mock: {violation})"
            return status, violation, _error(violation, message, param)
    return None


def _request_facts(truth: Doc, request: Request, parsed: Doc | None) -> Doc:
    body = parsed or {}
    model, messages, stream = body.get("model"), body.get("messages"), body.get("stream")
    call = request.call or request.seq
    return {
        "sha256": None if request.body is None else hashlib.sha256(request.body).hexdigest(),
        "model": _clip(model) if isinstance(model, str) else None,
        "message_count": len(cast(list[object], messages)) if isinstance(messages, list) else None,
        "stream": stream if isinstance(stream, bool) else None,
        **_header_facts(request.headers),
        **script.tool_facts(truth, call, declared_tools(body), tool_results(body), False),
    }


def respond(scenario: Doc, request: Request) -> tuple[Reply, Doc]:
    """The reply to one request, and the journal entry that records it."""
    if scenario.get("api") != API:
        raise ValueError(f"scenario {scenario.get('id')!r} does not speak {API}")
    truth: Doc = scenario["truth"]
    routed = (request.method, request.path) == ROUTE
    readable = request.body is not None and len(request.body) <= MAX_BODY_BYTES
    parsed = _parse(request.body) if routed and readable and request.body is not None else None
    broken = _check(truth, request, parsed)
    if broken is not None:
        status, violation, body = broken
    elif truth.get("error"):
        status, violation, body = 429, None, _error("429", RATE_LIMITED)
    else:
        reply_truth = script.reply_truth(truth, request.call or request.seq)
        status, violation, body = 200, None, _success(reply_truth)
    headers = (("content-type", CONTENT_TYPE), ("apim-request-id", request_id(request)))
    entry: Doc = {
        "seq": request.seq,
        "method": _clip(request.method),
        "path": _clip(request.path),
        "request": _request_facts(truth, request, parsed),
        "response": {"status": status, "sha256": hashlib.sha256(body).hexdigest()},
        "expected": violation is None,
        "violation": violation,
    }
    return Reply(status, headers, body), entry
