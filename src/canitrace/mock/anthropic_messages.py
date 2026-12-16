"""Pure core of the Anthropic Messages mock (ADR-0004, ADR-0018).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes. The request and
reply types, the body limit and the journal format are the OpenAI mock's (ADR-0011).
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any, cast

from canitrace.mock import script
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Reply, Request

Doc = dict[str, Any]

API = "anthropic.messages"
ROUTE = ("POST", "/v1/messages")
CONTENT = "canitrace mock reply."
# Header values the journal keeps. Every other header is recorded by name only (ADR-0011): the
# user agent and the SDK's x-stainless-* headers identify the client, anthropic-version and
# anthropic-beta the API version it speaks. x-api-key and authorization are never kept.
KEPT_HEADER = "user-agent"
KEPT_PREFIX = "x-stainless-"
KEPT_ANTHROPIC = ("anthropic-beta", "anthropic-version")
_MAX_VALUE = 512
# Rate-limit headers a successful reply carries as the real API's do, with fixed values and
# without the reset times (wall-clock). Error replies of the real API carry none. Clients that
# recognise Anthropic by them, as OBI does, see the mock as Anthropic (ADR-0021).
RATE_LIMIT_HEADERS = (
    ("anthropic-ratelimit-input-tokens-limit", "30000"),
    ("anthropic-ratelimit-input-tokens-remaining", "30000"),
    ("anthropic-ratelimit-output-tokens-limit", "8000"),
    ("anthropic-ratelimit-output-tokens-remaining", "8000"),
    ("anthropic-ratelimit-requests-limit", "50"),
    ("anthropic-ratelimit-requests-remaining", "49"),
)


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _request_id(request: Request) -> str:
    return f"req_canitrace_{request.seq}"


def _error(request: Request, kind: str, message: str) -> bytes:
    """Anthropic's error envelope: type "error", the error's type and message, the request id."""
    return _dumps(
        {
            "type": "error",
            "error": {"type": kind, "message": message},
            "request_id": _request_id(request),
        }
    )


def _content(truth: Doc) -> list[Doc]:
    """The reply's content blocks: one text block, or for a tool turn one ``tool_use`` block per
    tool call and no text, as the API reference's tool use example shows them (ADR-0033)."""
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        return [{"type": "text", "text": CONTENT}]
    return [
        {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
        for c in tool_calls
    ]


def declared_tools(body: Doc) -> list[str]:
    """The names of the tools a request declares."""
    names = [script.text(t.get("name")) for t in script.dicts(body.get("tools"))]
    return [name for name in names if name is not None]


def tool_results(body: Doc) -> list[script.Result]:
    """The ``tool_result`` blocks of a request's user messages, by ``tool_use_id``."""
    return [
        script.Result(script.text(block.get("tool_use_id")))
        for m in script.dicts(body.get("messages"))
        if m.get("role") == "user"
        for block in script.dicts(m.get("content"))
        if block.get("type") == "tool_result"
    ]


def continues_thread(truth: Doc, call: int, body: Doc) -> bool:
    """Whether a request continues a beta thread from the previous turn's reply.

    ``thread: {"type": "continue", "previous_message_id": ...}`` resumes server-held state, "so
    only the new turn's messages are sent" (``anthropic`` 2.18.0, ``BetaMessageThreadParam``);
    the SDK's tool runner sends it by default after ``{"type": "create"}``, and leaves out the
    tools and earlier messages. The mock holds no state: a continuation that names the previous
    turn's response id stands for it, and must carry that turn's tool results."""
    thread = body.get("thread")
    if not isinstance(thread, dict) or cast(Doc, thread).get("type") != "continue":
        return False
    previous = cast(Doc, thread).get("previous_message_id")
    return script.continues_previous_turn(truth, call, previous)


def _thread_type(body: Doc) -> str | None:
    thread = body.get("thread")
    kind = cast(Doc, thread).get("type") if isinstance(thread, dict) else None
    return _clip(kind) if isinstance(kind, str) else None


def _success(truth: Doc) -> bytes:
    """A Message. Anthropic reports input tokens without the cached ones, which the scenario's
    ``input_tokens`` (the conventions' count) includes, so the cached tokens are taken out.

    The text block has no ``citations`` and usage no ``server_tool_use``: the API reference
    documents both as "or null", but the real API leaves them out when they are null (responses
    recorded 2026-12-08, ADR-0018), and the SDK reads an absent one as None."""
    cache_read = truth.get("cache_read_input_tokens", 0)
    cache_creation = 0
    return _dumps(
        {
            "id": truth["response_id"],
            "type": "message",
            "role": "assistant",
            "model": truth["response_model"],
            "content": _content(truth),
            "stop_reason": truth["finish_reasons"][0],
            "stop_sequence": None,
            "stop_details": None,
            "container": None,
            "diagnostics": None,
            "usage": {
                "input_tokens": truth["input_tokens"] - cache_read - cache_creation,
                "output_tokens": truth["output_tokens"],
                "cache_creation_input_tokens": cache_creation,
                "cache_read_input_tokens": cache_read,
                "cache_creation": {"ephemeral_1h_input_tokens": 0, "ephemeral_5m_input_tokens": 0},
                "output_tokens_details": {"thinking_tokens": 0},
                "service_tier": "standard",
                "inference_geo": "global",
                "speed": "standard",
            },
        }
    )


def _clip(value: str) -> str:
    return value[:_MAX_VALUE]


def _header_facts(headers: Sequence[tuple[str, str]]) -> Doc:
    names = sorted({name.lower() for name, _ in headers})
    user_agent: str | None = None
    stainless: dict[str, str] = {}
    anthropic: dict[str, str] = {}
    for name, value in headers:
        lower = name.lower()
        if lower == KEPT_HEADER and user_agent is None:
            user_agent = _clip(value)
        elif lower.startswith(KEPT_PREFIX) and lower not in stainless:
            stainless[lower] = _clip(value)
        elif lower in KEPT_ANTHROPIC and lower not in anthropic:
            anthropic[lower] = _clip(value)
    return {
        "header_names": names,
        "propagation_headers": script.propagation_counts(headers),
        "user_agent": user_agent,
        "x_stainless": stainless,
        "anthropic": anthropic,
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
        message = f"Not found: {request.method} {request.path} (canitrace mock: unknown_route)"
        return 404, "unknown_route", _error(request, "not_found_error", message)
    if request.body is None or len(request.body) > MAX_BODY_BYTES:
        message = (
            f"Request body larger than {MAX_BODY_BYTES} bytes (canitrace mock: body_too_large)"
        )
        return 413, "body_too_large", _error(request, "request_too_large", message)
    body = parsed or {}
    messages, max_tokens = body.get("messages"), body.get("max_tokens")
    checks: list[tuple[bool, str, str]] = [
        ((request.call or request.seq) > truth["calls"], "too_many_requests", "More requests."),
        (parsed is None, "invalid_json", "The body is not a JSON object."),
        (body.get("model") != truth["request_model"], "model_mismatch", "Unexpected model."),
        (not isinstance(messages, list) or not messages, "missing_messages", "No messages."),
        (
            not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1,
            "missing_max_tokens",
            "max_tokens: a positive integer is required.",
        ),
        (body.get("stream") not in (None, False), "stream_unsupported", "No streaming."),
    ]
    call = request.call or request.seq
    continued = continues_thread(truth, call, body)
    tools = script.tool_violation(
        truth, call, declared_tools(body), tool_results(body), False, continued=continued
    )
    if tools is not None:
        checks.append((True, *tools))
    for broken, violation, text in checks:
        if broken:
            message = f"{text} (canitrace mock: {violation})"
            return 400, violation, _error(request, "invalid_request_error", message)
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
        **({"thread": _thread_type(body)} if "tools" in truth else {}),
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
        status, violation = 429, None
        message = "Number of request tokens has exceeded your rate limit (canitrace mock)."
        body = _error(request, "rate_limit_error", message)
    else:
        reply_truth = script.reply_truth(truth, request.call or request.seq)
        status, violation, body = 200, None, _success(reply_truth)
    headers = (
        *(RATE_LIMIT_HEADERS if status == 200 else ()),
        ("content-type", "application/json"),
        ("request-id", _request_id(request)),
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
