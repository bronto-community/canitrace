"""Pure core of the OpenAI Responses API mock (ADR-0004, ADR-0011).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes. The request and
reply types, the body limit, the response headers and the journal format are the Chat
Completions mock's.

``POST /v1/responses`` answers with a Response object, or, for ``"stream": true``, with the same
Response as server-sent events. A streamed reply is sent whole, with a content length: SDKs read
it event by event all the same. The journal records which of the two a request asked for.

Shapes, checked on 2026-12-21 (SOURCES below): a Response has ``object: "response"``, a
``status`` (``completed`` here), ``output`` items and ``usage`` with ``input_tokens`` (cached
tokens included), ``input_tokens_details.cached_tokens``, ``output_tokens`` and
``total_tokens``. Text is an output item ``{"type": "message", "role": "assistant", "content":
[{"type": "output_text", ...}]}``; a tool call is an output item ``{"type": "function_call",
"call_id", "name", "arguments"}`` with the arguments as a JSON string, and its result comes back
as an input item ``{"type": "function_call_output", "call_id", "output"}``. Function tools are
declared flat, ``{"type": "function", "name", "parameters"}``. A tool turn answers with its
function calls only, as the Chat Completions mock does (ADR-0033).

A request with ``previous_response_id`` continues the conversation the API keeps for a stored
response, and sends only the new input items. The mock keeps no state: naming the previous
turn's response id stands for the earlier turns, and the request must carry only the previous
turn's tool results, as for Anthropic's threads (``script.continues_previous_turn``).

The stream of one response, in order, each event with a ``sequence_number`` from 0 and as
``event: <type>`` plus ``data: <json>``; no ``[DONE]`` follows the last event:

- ``response.created`` and ``response.in_progress``, the Response with status ``in_progress``,
  no output and no usage;
- per output item, at ``output_index`` i: ``response.output_item.added`` (the item in progress),
  then for a message ``response.content_part.added``, ``response.output_text.delta`` (one per
  word), ``response.output_text.done`` and ``response.content_part.done``, for a function call
  ``response.function_call_arguments.delta`` and ``response.function_call_arguments.done``,
  then ``response.output_item.done`` (the item completed);
- ``response.completed``, the whole Response with its usage.

The openai SDKs' stream accumulators need a lifecycle event with the Response first (Python:
``response.created``), an item's ``output_item.added`` before its content events, the same item
id (for a function call the same ``call_id``) in ``output_item.done`` and
``response.completed``, every added item done before the response completes, and the same
response id throughout. Python's helper also needs a ``response.completed``.

The API reports a ``status``, not a finish reason. The scenario's ``finish_reasons`` is that
status, ``completed``; its equivalents are what instrumentations derive from it and the output
items: ``stop`` for a message, ``tool_call`` for a function call
(``opentelemetry-instrumentation-genai-openai`` 1.4b0, ``response_extractors.py``). The
operation is ``chat``: the conventions have no other value for a Responses call.

SOURCES (2026-12-21):

- OpenAI API reference, Responses and its streaming events:
  https://developers.openai.com/api/reference/resources/responses and
  https://developers.openai.com/api/reference/resources/responses/streaming-events
- openai-python 3.65.0 (the repository's pin), checked unchanged in wire shape against 3.74.1
  (latest, 2026-12-18): ``types/responses/response.py``, ``response_usage.py``,
  ``response_output_message.py``, ``response_function_tool_call.py``,
  ``response_stream_event.py`` and the accumulator ``lib/streaming/responses/_responses.py``
  (https://github.com/openai/openai-python/tree/v3.74.1/src/openai)
- openai-node 7.80.0 (latest, 2026-12-19): ``src/lib/responses/ResponseStream.ts`` and
  ``src/core/streaming.ts`` (https://github.com/openai/openai-node/tree/master/src)
- The instrumentation: https://github.com/open-telemetry/opentelemetry-python-genai, under
  ``instrumentation/opentelemetry-instrumentation-genai-openai/``; the conventions:
  https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/openai/README.md
"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any, cast

from canitrace.documents import canonical_json
from canitrace.mock import script
from canitrace.mock.openai_chat import API_HEADERS, MAX_BODY_BYTES, Reply, Request

Doc = dict[str, Any]

API = "openai.responses"
ROUTE = ("POST", "/v1/responses")
CREATED = 1796634000
CONTENT = "canitrace mock reply."
JSON = "application/json"
EVENT_STREAM = "text/event-stream; charset=utf-8"
# Header values the journal keeps, as for Chat Completions: the same SDKs send them. Every other
# header is recorded by name only (ADR-0011).
KEPT_HEADER = "user-agent"
KEPT_PREFIX = "x-stainless-"
_MAX_VALUE = 512


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _error(message: str, kind: str, code: str | None, param: str | None = None) -> bytes:
    """OpenAI's error envelope, the same for Responses as for Chat Completions."""
    return _dumps({"error": {"message": message, "type": kind, "param": param, "code": code}})


def _clip(value: str) -> str:
    return value[:_MAX_VALUE]


def _suffix(identifier: str, prefix: str) -> str:
    return identifier.removeprefix(prefix)


def message_id(truth: Doc) -> str:
    """The id of a reply's message item, from its response id: ``resp_x`` gives ``msg_x``."""
    return f"msg_{_suffix(truth['response_id'], 'resp_')}"


def function_call_id(tool_call: Doc) -> str:
    """The item id of a function call, from its call id: ``call_x`` gives ``fc_x``."""
    return f"fc_{_suffix(tool_call['id'], 'call_')}"


def _text_part(text: str) -> Doc:
    return {"type": "output_text", "text": text, "annotations": [], "logprobs": []}


def _message(truth: Doc, *, done: bool) -> Doc:
    return {
        "type": "message",
        "id": message_id(truth),
        "status": "completed" if done else "in_progress",
        "role": "assistant",
        "content": [_text_part(CONTENT)] if done else [],
    }


def _function_call(tool_call: Doc, *, done: bool) -> Doc:
    return {
        "type": "function_call",
        "id": function_call_id(tool_call),
        "call_id": tool_call["id"],
        "name": tool_call["name"],
        "arguments": script.arguments_json(tool_call) if done else "",
        "status": "completed" if done else "in_progress",
    }


def output(truth: Doc) -> list[Doc]:
    """The output items of a reply: one assistant message, or for a tool turn the turn's
    function calls without text (ADR-0033)."""
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        return [_message(truth, done=True)]
    return [_function_call(c, done=True) for c in tool_calls]


def _usage(truth: Doc) -> Doc:
    prompt, completion = truth["input_tokens"], truth["output_tokens"]
    return {
        "input_tokens": prompt,
        "input_tokens_details": {
            "cached_tokens": truth.get("cache_read_input_tokens", 0),
            "cache_write_tokens": 0,
        },
        "output_tokens": completion,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": prompt + completion,
    }


def _function_tools(body: Doc) -> list[Doc]:
    return [t for t in script.dicts(body.get("tools")) if t.get("type") == "function"]


def response(truth: Doc, body: Doc, *, done: bool = True) -> Doc:
    """The Response object of a reply; not ``done``, as a stream's first events carry it.

    Like the real API, it echoes the request's settings that shape the reply: instructions,
    function tools, ``previous_response_id`` and ``store``."""
    instructions = body.get("instructions")
    previous = body.get("previous_response_id")
    return {
        "id": truth["response_id"],
        "object": "response",
        "created_at": CREATED,
        "completed_at": CREATED if done else None,
        "status": truth["finish_reasons"][0] if done else "in_progress",
        "background": False,
        "error": None,
        "incomplete_details": None,
        "instructions": instructions if isinstance(instructions, str) else None,
        "max_output_tokens": None,
        "max_tool_calls": None,
        "metadata": {},
        "model": truth["response_model"],
        "output": output(truth) if done else [],
        "parallel_tool_calls": True,
        "previous_response_id": previous if isinstance(previous, str) else None,
        "reasoning": {"effort": None, "summary": None},
        "service_tier": "default",
        "store": body.get("store") is not False,
        "temperature": 1.0,
        "text": {"format": {"type": "text"}, "verbosity": "medium"},
        "tool_choice": "auto",
        "tools": _function_tools(body),
        "top_logprobs": 0,
        "top_p": 1.0,
        "truncation": "disabled",
        "usage": _usage(truth) if done else None,
        "user": None,
    }


def _deltas(text: str) -> list[str]:
    """A text cut into word-sized deltas that join back into it."""
    words = text.split(" ")
    return [word if i == 0 else f" {word}" for i, word in enumerate(words)]


def stream_events(truth: Doc, body: Doc) -> list[Doc]:
    """The events of a streamed reply, in order, each with its ``sequence_number``."""
    events: list[Doc] = [
        {"type": "response.created", "response": response(truth, body, done=False)},
        {"type": "response.in_progress", "response": response(truth, body, done=False)},
    ]
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        item = {"output_index": 0, "item_id": message_id(truth)}
        part = {**item, "content_index": 0}
        events += [
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": _message(truth, done=False),
            },
            {"type": "response.content_part.added", **part, "part": _text_part("")},
            *(
                {"type": "response.output_text.delta", **part, "delta": delta, "logprobs": []}
                for delta in _deltas(CONTENT)
            ),
            {"type": "response.output_text.done", **part, "text": CONTENT, "logprobs": []},
            {"type": "response.content_part.done", **part, "part": _text_part(CONTENT)},
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": _message(truth, done=True),
            },
        ]
    for index, tool_call in enumerate(tool_calls):
        item = {"output_index": index, "item_id": function_call_id(tool_call)}
        arguments = script.arguments_json(tool_call)
        events += [
            {
                "type": "response.output_item.added",
                "output_index": index,
                "item": _function_call(tool_call, done=False),
            },
            {"type": "response.function_call_arguments.delta", **item, "delta": arguments},
            {"type": "response.function_call_arguments.done", **item, "arguments": arguments},
            {
                "type": "response.output_item.done",
                "output_index": index,
                "item": _function_call(tool_call, done=True),
            },
        ]
    events.append({"type": "response.completed", "response": response(truth, body)})
    return [{**event, "sequence_number": n} for n, event in enumerate(events)]


def _sse(events: Sequence[Doc]) -> bytes:
    return b"".join(
        b"event: " + event["type"].encode() + b"\ndata: " + _dumps(event) + b"\n\n"
        for event in events
    )


def declared_tools(body: Doc) -> list[str]:
    """The names of the function tools a request declares: ``{"type": "function", "name"}``."""
    names = [script.text(t.get("name")) for t in _function_tools(body)]
    return [name for name in names if name is not None]


def _input_items(body: Doc) -> list[Doc]:
    return script.dicts(body.get("input"))


def tool_results(body: Doc) -> list[script.Result]:
    """The tool results a request carries: its ``function_call_output`` items, by ``call_id``."""
    return [
        script.Result(script.text(item.get("call_id")))
        for item in _input_items(body)
        if item.get("type") == "function_call_output"
    ]


def continues_response(truth: Doc, call: int, body: Doc) -> bool:
    """Whether a request continues the previous turn's stored response by its id."""
    return script.continues_previous_turn(truth, call, body.get("previous_response_id"))


def _input_count(body: Doc) -> int | None:
    """The number of input items; a string input is one user message, if it is not empty."""
    value = body.get("input")
    if isinstance(value, str):
        return 1 if value else 0
    return len(cast(list[object], value)) if isinstance(value, list) else None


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
    call = request.call or request.seq
    body = parsed or {}
    checks: list[tuple[bool, str, str, str | None]] = [
        (call > truth["calls"], "too_many_requests", "More requests than scripted.", None),
        (parsed is None, "invalid_json", "The body is not a JSON object.", None),
        (
            body.get("model") != truth["request_model"],
            "model_mismatch",
            "Unexpected model.",
            "model",
        ),
        (not _input_count(body), "missing_input", "No input.", "input"),
        (
            body.get("stream") not in (None, False, True),
            "invalid_stream",
            "stream is not a boolean.",
            "stream",
        ),
    ]
    continued = continues_response(truth, call, body)
    tools = script.tool_violation(
        truth, call, declared_tools(body), tool_results(body), False, continued=continued
    )
    if tools is not None:
        violation, text = tools
        param = "tools" if violation == "tools_missing" else "input"
        checks.append((True, violation, text, param))
    for broken, violation, text, param in checks:
        if broken:
            message = f"{text} (canitrace mock: {violation})"
            return 400, violation, _error(message, "invalid_request_error", violation, param)
    return None


def _request_facts(truth: Doc, request: Request, parsed: Doc | None) -> Doc:
    body = parsed or {}
    model, stream = body.get("model"), body.get("stream")
    call = request.call or request.seq
    facts: Doc = {
        "sha256": None if request.body is None else hashlib.sha256(request.body).hexdigest(),
        "model": _clip(model) if isinstance(model, str) else None,
        "message_count": _input_count(body),
        "stream": stream if isinstance(stream, bool) else None,
        **_header_facts(request.headers),
        **script.tool_facts(truth, call, declared_tools(body), tool_results(body), False),
    }
    if "tools" in truth:
        facts["previous_response"] = isinstance(body.get("previous_response_id"), str)
    return facts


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
            body = _sse(stream_events(reply_truth, request_body))
        else:
            body = _dumps(response(reply_truth, request_body))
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
