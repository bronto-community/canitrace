"""Pure core of the OpenAI Chat Completions mock (ADR-0004, ADR-0011).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from canitrace.documents import canonical_json, digest
from canitrace.mock import script

Doc = dict[str, Any]

API = "openai.chat_completions"
ROUTE = ("POST", "/v1/chat/completions")
JSON = "application/json"
EVENT_STREAM = "text/event-stream; charset=utf-8"
MAX_BODY_BYTES = 1024 * 1024
CREATED = 1796634000
CONTENT = "canitrace mock reply."
FINGERPRINT = "fp_canitrace"
# Response headers every reply carries as the real API's do, with fixed values: the API version
# and the processing time. Clients that recognise OpenAI by them, as OBI does, see the mock as
# OpenAI (ADR-0021).
API_HEADERS = (("openai-processing-ms", "1"), ("openai-version", "2020-10-01"))
# Header values the journal keeps. Every other header is recorded by name only (ADR-0011).
KEPT_HEADER = "user-agent"
KEPT_PREFIX = "x-stainless-"
_MAX_VALUE = 512


@dataclass(frozen=True, slots=True)
class Request:
    """One request as the server read it.

    ``seq`` counts every request the mock received, from 1. ``call`` counts only requests to the
    served route, so a client that first probes another path does not use up the script; it
    defaults to ``seq``. ``path`` excludes the query string. ``body`` is None when the body was
    larger than MAX_BODY_BYTES and was not read.
    """

    seq: int
    method: str
    path: str
    headers: Sequence[tuple[str, str]]
    body: bytes | None
    call: int | None = None


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    headers: tuple[tuple[str, str], ...]
    body: bytes


def script_sha256(scenario: Doc) -> str:
    """The run manifest's ``mock.script_sha256``: the digest of the scenario document."""
    return digest(scenario)


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _error(message: str, kind: str, code: str | None, param: str | None = None) -> bytes:
    return _dumps({"error": {"message": message, "type": kind, "param": param, "code": code}})


def assistant_message(truth: Doc) -> Doc:
    """The assistant message of a reply: text, or for a tool turn the turn's tool calls without
    text, each with its arguments as a JSON string (ADR-0033). Azure OpenAI's is the same."""
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        return {"role": "assistant", "content": CONTENT, "refusal": None, "annotations": []}
    return {
        "role": "assistant",
        "content": None,
        "refusal": None,
        "annotations": [],
        "tool_calls": [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": script.arguments_json(c)},
            }
            for c in tool_calls
        ],
    }


def declared_tools(body: Doc) -> list[str]:
    """The names of the function tools a request declares."""
    functions = [t.get("function") for t in script.dicts(body.get("tools"))]
    names = [script.text(f.get("name")) for f in script.dicts(functions)]
    return [name for name in names if name is not None]


def tool_results(body: Doc) -> list[script.Result]:
    """The tool results a request carries: its ``tool`` messages, by ``tool_call_id``."""
    return [
        script.Result(script.text(m.get("tool_call_id")))
        for m in script.dicts(body.get("messages"))
        if m.get("role") == "tool"
    ]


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
            "service_tier": "default",
            "system_fingerprint": FINGERPRINT,
        }
    )


def _deltas(text: str) -> list[str]:
    """A text cut into word-sized deltas that join back into it."""
    words = text.split(" ")
    return [word if i == 0 else f" {word}" for i, word in enumerate(words)]


def stream_chunks(truth: Doc, body: Doc) -> list[Doc]:
    """The chunks of a streamed reply, in order: the role, the content (or each tool call whole),
    the finish reason, and, when ``stream_options.include_usage`` is set, a last chunk with the
    usage and no choices; then every earlier chunk carries ``usage: null``, as the API's do."""
    options = body.get("stream_options")
    with_usage = isinstance(options, dict) and cast(Doc, options).get("include_usage") is True
    base: Doc = {
        "id": truth["response_id"],
        "object": "chat.completion.chunk",
        "created": CREATED,
        "model": truth["response_model"],
        "service_tier": "default",
        "system_fingerprint": FINGERPRINT,
    }

    def chunk(delta: Doc, finish: str | None = None) -> Doc:
        choice = {"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish}
        return {**base, "choices": [choice], **({"usage": None} if with_usage else {})}

    tool_calls = script.dicts(truth.get("tool_calls"))
    if tool_calls:
        deltas = [
            {
                "tool_calls": [
                    {
                        "index": index,
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": script.arguments_json(c)},
                    }
                ]
            }
            for index, c in enumerate(tool_calls)
        ]
        chunks = [
            chunk({"role": "assistant", "content": None, "refusal": None}),
            *map(chunk, deltas),
        ]
    else:
        chunks = [
            chunk({"role": "assistant", "content": "", "refusal": None}),
            *(chunk({"content": text}) for text in _deltas(CONTENT)),
        ]
    chunks.append(chunk({}, truth["finish_reasons"][0]))
    if with_usage:
        prompt, completion = truth["input_tokens"], truth["output_tokens"]
        usage = {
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
        }
        chunks.append({**base, "choices": [], "usage": usage})
    return chunks


def _sse(chunks: Sequence[Doc]) -> bytes:
    return b"".join(b"data: " + _dumps(c) + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"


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
        message = f"Invalid URL ({request.method} {request.path}) (canitrace mock)."
        return 404, "unknown_route", _error(message, "invalid_request_error", None)
    if request.body is None or len(request.body) > MAX_BODY_BYTES:
        message = f"Request body larger than {MAX_BODY_BYTES} bytes (canitrace mock)."
        return 413, "body_too_large", _error(message, "invalid_request_error", "request_too_large")
    checks: list[tuple[bool, str, str, str | None]] = [
        (
            (request.call or request.seq) > truth["calls"],
            "too_many_requests",
            "More requests than scripted.",
            None,
        ),
        (parsed is None, "invalid_json", "The body is not a JSON object.", None),
    ]
    body = parsed or {}
    messages = body.get("messages")
    checks += [
        (
            body.get("model") != truth["request_model"],
            "model_mismatch",
            "Unexpected model.",
            "model",
        ),
        (
            not isinstance(messages, list) or not messages,
            "missing_messages",
            "No messages.",
            "messages",
        ),
        (
            body.get("stream") not in (None, False, True),
            "invalid_stream",
            "stream is not a boolean.",
            "stream",
        ),
    ]
    call = request.call or request.seq
    tools = script.tool_violation(truth, call, declared_tools(body), tool_results(body), False)
    if tools is not None:
        violation, text = tools
        param = "tools" if violation == "tools_missing" else "messages"
        checks.append((True, violation, text, param))
    for broken, violation, text, param in checks:
        if broken:
            message = f"{text} (canitrace mock: {violation})"
            return 400, violation, _error(message, "invalid_request_error", violation, param)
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
    content_type = JSON
    if broken is not None:
        status, violation, body = broken
    elif truth.get("error"):
        status, violation = 429, None
        body = _error("Rate limit reached (canitrace mock).", "requests", "rate_limit_exceeded")
    else:
        reply_truth = script.reply_truth(truth, request.call or request.seq)
        request_body = parsed or {}
        status, violation = 200, None
        if request_body.get("stream") is True:
            content_type = EVENT_STREAM
            body = _sse(stream_chunks(reply_truth, request_body))
        else:
            body = _success(reply_truth)
    headers = (
        ("content-type", content_type),
        *API_HEADERS,
        ("x-request-id", f"req_canitrace_{request.seq}"),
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


def journal_line(entry: Doc) -> bytes:
    """One journal entry as a canonical JSON line (ADR-0009)."""
    return canonical_json(entry)
