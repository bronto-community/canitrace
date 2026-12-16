"""Pure core of the Amazon Bedrock Converse mock (ADR-0004, ADR-0022).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes. The request and
reply types, the body limit and the journal format are the OpenAI mock's (ADR-0011).

Bedrock Runtime is an AWS rest-json service: the model is part of the path
(``POST /model/{modelId}/converse``, percent-encoded by the SDK), an error is its HTTP status,
an ``x-amzn-ErrorType`` header naming the exception and a body ``{"message": ...}``, and every
reply carries an ``x-amzn-RequestId``. The shapes are those of the service model botocore ships
(``botocore/data/bedrock-runtime/2023-09-30/service-2.json``), which fidelity B checks against.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any, cast
from urllib.parse import unquote

from canitrace.mock import script
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Reply, Request

Doc = dict[str, Any]

API = "aws.bedrock.converse"
METHOD = "POST"
_ROUTE = re.compile(r"/model/(?P<model>[^/]+)/(?P<operation>converse|converse-stream)")
CONTENT = "canitrace mock reply."
LATENCY_MS = 1
"""``metrics.latencyMs`` is the service's measured latency; a fixed value keeps replies stable."""
ERROR_NAMESPACE = "http://internal.amazon.com/coral/com.amazon.bedrock/"
"""The suffix of ``x-amzn-ErrorType`` in recorded Bedrock errors (ADR-0022)."""
THROTTLED = "Too many requests, please wait before trying again."
# Header values the journal keeps. Every other header is recorded by name only (ADR-0011): the
# user agent identifies boto3 and botocore, amz-sdk-request the attempt and retry budget. The
# SigV4 authorization, the signing date, the security token and amz-sdk-invocation-id (random
# per call) are never kept.
KEPT_HEADER = "user-agent"
KEPT_AMZ = ("amz-sdk-request",)
_MAX_VALUE = 512


def served(method: str, path: str) -> bool:
    """Whether a request is for the operation the mock serves: Converse, for any model id (a
    different model is a violation of the script, not an unknown route). ConverseStream counts
    too, so that streaming is journaled as such."""
    return method == METHOD and _ROUTE.fullmatch(path) is not None


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def request_id(request: Request) -> str:
    """A fixed, UUID-shaped request id per sequence number, like the real ``x-amzn-RequestId``."""
    return f"00000000-0000-4000-8000-{request.seq:012d}"


def _error(kind: str, message: str) -> tuple[tuple[str, str], bytes]:
    """The rest-json error of AWS services: the exception in a header, the message in the body."""
    return ("x-amzn-ErrorType", f"{kind}:{ERROR_NAMESPACE}"), _dumps({"message": message})


def _content(truth: Doc) -> list[Doc]:
    """The reply message's content blocks: one text block, or for a tool turn one ``toolUse``
    block per tool call and no text (ADR-0033). ``toolUseId`` follows the service model's
    pattern, ``[a-zA-Z0-9_.:-]+`` of 1 to 64 characters, which the scenario's ids keep."""
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        return [{"text": CONTENT}]
    return [
        {"toolUse": {"toolUseId": c["id"], "name": c["name"], "input": c["arguments"]}}
        for c in tool_calls
    ]


def declared_tools(body: Doc) -> list[str]:
    """The names of the tools a request declares in ``toolConfig.tools[].toolSpec``."""
    configs = script.dicts([body.get("toolConfig")])
    tools = [t for config in configs for t in script.dicts(config.get("tools"))]
    specs = script.dicts([t.get("toolSpec") for t in tools])
    names = [script.text(spec.get("name")) for spec in specs]
    return [name for name in names if name is not None]


def tool_results(body: Doc) -> list[script.Result]:
    """The ``toolResult`` blocks of a request's messages, by ``toolUseId``."""
    blocks = [
        block.get("toolResult")
        for m in script.dicts(body.get("messages"))
        for block in script.dicts(m.get("content"))
    ]
    return [script.Result(script.text(result.get("toolUseId"))) for result in script.dicts(blocks)]


def _success(truth: Doc) -> bytes:
    """A ConverseResponse. Bedrock reports ``inputTokens`` without the tokens read from or
    written to the cache ("inputTokens represents only the non-cached input tokens", prompt
    caching guide), which the scenario's ``input_tokens`` (the conventions' count) includes, so
    the cached tokens are taken out. The cache counts appear only when the scenario uses the
    cache, as in recorded responses without a cache point.

    Recorded responses (2026-12-09, ADR-0022) carry members of ``usage`` the service model does
    not declare, and the mock serves them too: ``serverToolUsage: {}`` on every success, and the
    cache counts a second time as ``cacheReadInputTokenCount`` and
    ``cacheWriteInputTokenCount``. botocore drops undeclared members when it parses, so only a
    reader of the raw bytes sees them. ``totalTokens`` counts the cached tokens, as recorded."""
    cache_read = truth.get("cache_read_input_tokens")
    usage: Doc = {"outputTokens": truth["output_tokens"], "serverToolUsage": {}}
    if cache_read is None:
        usage["inputTokens"] = truth["input_tokens"]
    else:
        usage.update(
            inputTokens=truth["input_tokens"] - cache_read,
            cacheReadInputTokens=cache_read,
            cacheWriteInputTokens=0,
            cacheReadInputTokenCount=cache_read,
            cacheWriteInputTokenCount=0,
        )
    usage["totalTokens"] = truth["input_tokens"] + truth["output_tokens"]
    return _dumps(
        {
            "output": {"message": {"role": "assistant", "content": _content(truth)}},
            "stopReason": truth["finish_reasons"][0],
            "usage": usage,
            "metrics": {"latencyMs": LATENCY_MS},
        }
    )


def _clip(value: str) -> str:
    return value[:_MAX_VALUE]


def _user_agent(value: str) -> str:
    """The user agent with the ids of its ``m/`` component (the SDK features the call used)
    sorted. botocore collects them in a set, so their order changes from one process to the
    next while the client and the call are the same, and the journal must not (ADR-0013)."""
    return " ".join(
        "m/" + ",".join(sorted(part[2:].split(","))) if part.startswith("m/") else part
        for part in value.split(" ")
    )


def _header_facts(headers: Sequence[tuple[str, str]]) -> Doc:
    names = sorted({name.lower() for name, _ in headers})
    user_agent: str | None = None
    amz: dict[str, str] = {}
    for name, value in headers:
        lower = name.lower()
        if lower == KEPT_HEADER and user_agent is None:
            user_agent = _clip(_user_agent(value))
        elif lower in KEPT_AMZ and lower not in amz:
            amz[lower] = _clip(value)
    return {
        "header_names": names,
        "propagation_headers": script.propagation_counts(headers),
        "user_agent": user_agent,
        "amz_sdk": amz,
    }


def _parse(body: bytes) -> Doc | None:
    try:
        parsed: object = json.loads(body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return cast(Doc, parsed) if isinstance(parsed, dict) else None


def _route(path: str) -> tuple[str, str] | None:
    """The decoded model id and the operation of a served path."""
    match = _ROUTE.fullmatch(path)
    return None if match is None else (unquote(match["model"]), match["operation"])


def _check(truth: Doc, request: Request, parsed: Doc | None) -> tuple[int, str, str, str] | None:
    """The first way the request breaks the script, as (status, violation, exception, message),
    or None."""
    route = _route(request.path) if request.method == METHOD else None
    if route is None:
        message = f"Not found: {request.method} {request.path} (canitrace mock: unknown_route)"
        return 404, "unknown_route", "ResourceNotFoundException", message
    model, operation = route
    if request.body is None or len(request.body) > MAX_BODY_BYTES:
        message = (
            f"Request body larger than {MAX_BODY_BYTES} bytes (canitrace mock: body_too_large)"
        )
        return 400, "body_too_large", "ValidationException", message
    body = parsed or {}
    messages = body.get("messages")
    checks: list[tuple[bool, str, str]] = [
        ((request.call or request.seq) > truth["calls"], "too_many_requests", "More requests."),
        (parsed is None, "invalid_json", "The body is not a JSON object."),
        (model != truth["request_model"], "model_mismatch", "Unexpected model."),
        (not isinstance(messages, list) or not messages, "missing_messages", "No messages."),
        (operation != "converse", "stream_unsupported", "No streaming."),
    ]
    call = request.call or request.seq
    tools = script.tool_violation(truth, call, declared_tools(body), tool_results(body), False)
    if tools is not None:
        checks.append((True, *tools))
    for broken, violation, text in checks:
        if broken:
            return 400, violation, "ValidationException", f"{text} (canitrace mock: {violation})"
    return None


def _request_facts(truth: Doc, request: Request, parsed: Doc | None) -> Doc:
    route = _route(request.path) if request.method == METHOD else None
    body = parsed or {}
    messages = body.get("messages")
    call = request.call or request.seq
    return {
        "sha256": None if request.body is None else hashlib.sha256(request.body).hexdigest(),
        "model": None if route is None else _clip(route[0]),
        "message_count": len(cast(list[object], messages)) if isinstance(messages, list) else None,
        "stream": None if route is None else route[1] == "converse-stream",
        **_header_facts(request.headers),
        **script.tool_facts(truth, call, declared_tools(body), tool_results(body), False),
    }


def respond(scenario: Doc, request: Request) -> tuple[Reply, Doc]:
    """The reply to one request, and the journal entry that records it."""
    if scenario.get("api") != API:
        raise ValueError(f"scenario {scenario.get('id')!r} does not speak {API}")
    truth: Doc = scenario["truth"]
    routed = served(request.method, request.path)
    readable = request.body is not None and len(request.body) <= MAX_BODY_BYTES
    parsed = _parse(request.body) if routed and readable and request.body is not None else None
    broken = _check(truth, request, parsed)
    error_header: tuple[tuple[str, str], ...] = ()
    if broken is not None:
        status, violation, kind, message = broken
        header, body = _error(kind, message)
        error_header = (header,)
    elif truth.get("error"):
        status, violation = 429, None
        header, body = _error("ThrottlingException", THROTTLED)
        error_header = (header,)
    else:
        reply_truth = script.reply_truth(truth, request.call or request.seq)
        status, violation, body = 200, None, _success(reply_truth)
    headers = (
        ("content-type", "application/json"),
        *error_header,
        ("x-amzn-RequestId", request_id(request)),
    )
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
