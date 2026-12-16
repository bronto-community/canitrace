"""Pure core of the Gemini API generateContent mock (ADR-0004, ADR-0023).

Given a scenario document and one request, it returns the reply and the journal entry. There is
no I/O and no clock: the same scenario and request always give the same bytes. The request and
reply types, the body limit and the journal format are the OpenAI mock's (ADR-0011).

The Gemini Developer API (``generativelanguage.googleapis.com``) is a Google REST API: the model
is part of the path (``POST /v1/models/{model}:generateContent``, ``v1`` being the version the
Google GenAI SDK speaks by default), the API key travels in ``x-goog-api-key``, and an error is
Google's JSON error envelope ``{"error": {"code", "message", "status"}}`` (AIP-193). The shapes
are those of the API's discovery document, which fidelity B checks against
(``tests/fixtures/gemini/``).
"""

import base64
import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any, cast
from urllib.parse import unquote

from canitrace.mock import script
from canitrace.mock.openai_chat import MAX_BODY_BYTES, Reply, Request

Doc = dict[str, Any]

API = "gcp.gemini.generate_content"
METHOD = "POST"
_ROUTE = re.compile(
    r"/v1/models/(?P<model>[^/:]+):(?P<operation>generateContent|streamGenerateContent)"
)
CONTENT = "canitrace mock reply."
CONTENT_TYPE = "application/json; charset=UTF-8"
SERVICE_TIER = "standard"
"""The tier that served a request, in ``usageMetadata.serviceTier`` and the
``x-gemini-service-tier`` header of a success, as real responses to a request that asks for no
tier carry them (ADR-0023). OBI recognises the Gemini API by that header (ADR-0021)."""
THOUGHT_SIGNATURE = base64.b64encode(b"canitrace mock thought signature").decode()
"""The text part's ``thoughtSignature``. Recorded responses (2026-12-09, ADR-0023) carry one on
the text part even when ``usageMetadata`` reports no thinking tokens; the value is opaque bytes,
base64 in JSON, and a fixed one keeps replies stable."""
EXHAUSTED = "Resource has been exhausted (e.g. check quota)."
"""The message of the error scenario's 429 ``RESOURCE_EXHAUSTED``."""
# Header values the journal keeps. Every other header is recorded by name only (ADR-0011): the
# user agent and x-goog-api-client identify the SDK and its version. x-goog-api-key (the API key)
# and any authorization header are never kept.
KEPT_HEADERS = ("user-agent", "x-goog-api-client")
_MAX_VALUE = 512
# The canonical status of each HTTP status the mock answers with (google.rpc.Code, AIP-193).
STATUS = {400: "INVALID_ARGUMENT", 404: "NOT_FOUND", 429: "RESOURCE_EXHAUSTED"}


def served(method: str, path: str) -> bool:
    """Whether a request is for the operation the mock serves: generateContent, for any model (a
    different model is a violation of the script, not an unknown route). streamGenerateContent
    counts too, so that streaming is journaled as such."""
    return method == METHOD and _ROUTE.fullmatch(path) is not None


def _dumps(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _error(status: int, message: str) -> bytes:
    """Google's JSON error envelope: the HTTP status, its canonical name and a message."""
    return _dumps({"error": {"code": status, "message": message, "status": STATUS[status]}})


def _text_tokens(count: int) -> list[Doc]:
    return [{"modality": "TEXT", "tokenCount": count}]


def _parts(truth: Doc) -> list[Doc]:
    """The candidate's parts: one text part, or for a tool turn one ``functionCall`` part per
    tool call and no text (ADR-0033). The id is sent when the scenario has one (FunctionCall.id
    is optional in the reference; a recording settles whether the real API sends it). As with
    the text part, the first part carries the thought signature: in generateContent, signatures
    can sit inside functionCall parts (Gemini thinking guide, 2026-12-15)."""
    tool_calls = script.dicts(truth.get("tool_calls"))
    if not tool_calls:
        return [{"text": CONTENT, "thoughtSignature": THOUGHT_SIGNATURE}]
    parts: list[Doc] = []
    for c in tool_calls:
        call: Doc = {"name": c["name"], "args": c["arguments"]}
        if "id" in c:
            call["id"] = c["id"]
        parts.append({"functionCall": call})
    parts[0]["thoughtSignature"] = THOUGHT_SIGNATURE
    return parts


def declared_tools(body: Doc) -> list[str]:
    """The names of the functions a request declares in ``tools[].functionDeclarations``."""
    declarations = [
        d
        for t in script.dicts(body.get("tools"))
        for d in script.dicts(t.get("functionDeclarations"))
    ]
    names = [script.text(d.get("name")) for d in declarations]
    return [name for name in names if name is not None]


def tool_results(body: Doc) -> list[script.Result]:
    """The ``functionResponse`` parts of a request's contents, by id and function name."""
    responses = [
        part.get("functionResponse")
        for content in script.dicts(body.get("contents"))
        for part in script.dicts(content.get("parts"))
    ]
    return [
        script.Result(script.text(r.get("id")), script.text(r.get("name")))
        for r in script.dicts(responses)
    ]


def _success(truth: Doc) -> bytes:
    """A GenerateContentResponse. The Gemini API's ``promptTokenCount`` already includes the
    tokens served from the cache ("the total effective prompt size"), which
    ``cachedContentTokenCount`` reports apart, so it is the scenario's ``input_tokens`` (the
    conventions' count) as is. The cache counts appear only when the scenario uses the cache, as
    with implicit caching in real responses."""
    usage: Doc = {
        "promptTokenCount": truth["input_tokens"],
        "candidatesTokenCount": truth["output_tokens"],
        "totalTokenCount": truth["input_tokens"] + truth["output_tokens"],
        "promptTokensDetails": _text_tokens(truth["input_tokens"]),
        "serviceTier": SERVICE_TIER,
    }
    cache_read = truth.get("cache_read_input_tokens")
    if cache_read is not None:
        usage["cachedContentTokenCount"] = cache_read
        usage["cacheTokensDetails"] = _text_tokens(cache_read)
    return _dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": _parts(truth),
                        "role": "model",
                    },
                    "finishReason": truth["finish_reasons"][0],
                    "index": 0,
                }
            ],
            "usageMetadata": usage,
            "modelVersion": truth["response_model"],
            "responseId": truth["response_id"],
        }
    )


def _clip(value: str) -> str:
    return value[:_MAX_VALUE]


def _header_facts(headers: Sequence[tuple[str, str]]) -> Doc:
    names = sorted({name.lower() for name, _ in headers})
    kept: dict[str, str] = {}
    for name, value in headers:
        lower = name.lower()
        if lower in KEPT_HEADERS and lower not in kept:
            kept[lower] = _clip(value)
    return {
        "header_names": names,
        "propagation_headers": script.propagation_counts(headers),
        "client": kept,
    }


def _parse(body: bytes) -> Doc | None:
    try:
        parsed: object = json.loads(body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return cast(Doc, parsed) if isinstance(parsed, dict) else None


def _route(path: str) -> tuple[str, str] | None:
    """The decoded model and the operation of a served path."""
    match = _ROUTE.fullmatch(path)
    return None if match is None else (unquote(match["model"]), match["operation"])


def _check(truth: Doc, request: Request, parsed: Doc | None) -> tuple[int, str, str] | None:
    """The first way the request breaks the script, as (status, violation, message), or None."""
    route = _route(request.path) if request.method == METHOD else None
    if route is None:
        message = f"Not found: {request.method} {request.path} (canitrace mock: unknown_route)"
        return 404, "unknown_route", message
    model, operation = route
    if request.body is None or len(request.body) > MAX_BODY_BYTES:
        message = (
            f"Request body larger than {MAX_BODY_BYTES} bytes (canitrace mock: body_too_large)"
        )
        return 400, "body_too_large", message
    body = parsed or {}
    contents = body.get("contents")
    call = request.call or request.seq
    over = call > truth["calls"]
    checks: list[tuple[bool, int, str, str]] = [
        (over, 400, "too_many_requests", "More requests."),
        (parsed is None, 400, "invalid_json", "The body is not a JSON object."),
        (model != truth["request_model"], 404, "model_mismatch", f"models/{model} is not found."),
        (not isinstance(contents, list) or not contents, 400, "missing_contents", "No contents."),
        (operation != "generateContent", 400, "stream_unsupported", "No streaming."),
    ]
    tools = script.tool_violation(truth, call, declared_tools(body), tool_results(body), True)
    if tools is not None:
        checks.append((True, 400, *tools))
    for broken, status, violation, text in checks:
        if broken:
            return status, violation, f"{text} (canitrace mock: {violation})"
    return None


def _request_facts(truth: Doc, request: Request, parsed: Doc | None) -> Doc:
    route = _route(request.path) if request.method == METHOD else None
    body = parsed or {}
    contents = body.get("contents")
    call = request.call or request.seq
    return {
        "sha256": None if request.body is None else hashlib.sha256(request.body).hexdigest(),
        "model": None if route is None else _clip(route[0]),
        "message_count": len(cast(list[object], contents)) if isinstance(contents, list) else None,
        "stream": None if route is None else route[1] == "streamGenerateContent",
        **_header_facts(request.headers),
        **script.tool_facts(truth, call, declared_tools(body), tool_results(body), True),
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
    tier: tuple[tuple[str, str], ...] = ()
    if broken is not None:
        status, violation, message = broken
        body = _error(status, message)
    elif truth.get("error"):
        status, violation, body = 429, None, _error(429, EXHAUSTED)
    else:
        reply_truth = script.reply_truth(truth, request.call or request.seq)
        status, violation, body = 200, None, _success(reply_truth)
        tier = (("x-gemini-service-tier", SERVICE_TIER),)
    headers = (("content-type", CONTENT_TYPE), *tier)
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
