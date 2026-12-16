"""The script of a scenario, call by call, shared by every API's pure core (ADR-0033).

A scenario without ``turns`` answers every call with its truth, as before. A scenario with
``turns`` answers call N with turn N: the turn's keys over the scenario's (the response model,
for example, is the scenario's). Each API reads the tools a request declares and the tool results
it carries in its own shape and hands them here, so the rules are the same for every API:

- ``tools_missing``: a tool of the truth's ``tools`` is not declared;
- ``tool_result_missing``: a tool call of an earlier turn has no result in the request.

A request that continues server-held state from the previous turn's reply (Anthropic's beta
threads, which the Anthropic SDK's tool runner uses by default) sends only the new turn: it may
leave out the tools, and needs only the previous turn's results.

The journal records the declared tool names and the number of results that answer a scripted
tool call, never arguments or results.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, cast

Doc = dict[str, Any]

PROPAGATION_HEADERS = ("baggage", "traceparent", "tracestate")
"""Headers whose occurrences the journal counts per request, for rubric v2's dup.propagation
(ADR-0031). Counts only, never values."""

MAX_TOOL_NAMES = 32
"""Declared tool names the journal keeps; a request that declares more is cut off there."""
_MAX_NAME = 128


@dataclass(frozen=True, slots=True)
class Result:
    """One tool result in a request: the id it names and, for an API that names the function
    in its result (Gemini), the function's name."""

    id: str | None
    name: str | None = None


def dicts(value: object) -> list[Doc]:
    """The JSON objects of a JSON array; anything else is no objects."""
    if not isinstance(value, list):
        return []
    return [cast(Doc, item) for item in cast(list[object], value) if isinstance(item, dict)]


def text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def reply_truth(truth: Doc, call: int) -> Doc:
    """The true values of the reply to the given call (from 1)."""
    turns = dicts(truth.get("turns"))
    if not turns:
        return truth
    return {**truth, **turns[min(call, len(turns)) - 1]}


def earlier_tool_calls(truth: Doc, call: int, *, continued: bool = False) -> list[Doc]:
    """The tool calls of the turns before the given call, which its request must answer; for a
    request that continues server-held state, those of the previous turn only."""
    turns = dicts(truth.get("turns"))[max(call - 2, 0) if continued else 0 : max(call - 1, 0)]
    return [tool_call for turn in turns for tool_call in dicts(turn.get("tool_calls"))]


def continues_previous_turn(truth: Doc, call: int, previous_id: object) -> bool:
    """Whether a request continues server-held conversation state from the previous turn's
    reply, named by its response id (Anthropic's beta threads, below)."""
    turns = dicts(truth.get("turns"))
    if not 2 <= call <= len(turns) or not isinstance(previous_id, str):
        return False
    return previous_id == turns[call - 2].get("response_id")


def arguments_json(tool_call: Doc) -> str:
    """A tool call's arguments as the JSON string OpenAI's chat completions send."""
    return json.dumps(tool_call["arguments"], separators=(",", ":"), ensure_ascii=False)


def _answers(result: Result, tool_call: Doc, by_name: bool) -> bool:
    if by_name:
        same_id = "id" not in tool_call or result.id == tool_call["id"]
        return result.name == tool_call["name"] and same_id
    return result.id is not None and result.id == tool_call.get("id")


def _matching(results: Iterable[Result], tool_calls: Sequence[Doc], by_name: bool) -> int:
    return sum(1 for r in results if any(_answers(r, c, by_name) for c in tool_calls))


def propagation_counts(headers: Sequence[tuple[str, str]]) -> dict[str, int]:
    """How often each propagation header occurs in a request, by lower-case name (ADR-0031)."""
    names = [name.lower() for name, _ in headers]
    return {header: names.count(header) for header in PROPAGATION_HEADERS}


def tool_violation(
    truth: Doc,
    call: int,
    declared: Sequence[str],
    results: Sequence[Result],
    by_name: bool,
    *,
    continued: bool = False,
) -> tuple[str, str] | None:
    """The first way the request breaks the tool script, as (violation, message), or None.

    ``by_name``: results name the function and an id only if the call had one (Gemini).
    ``continued``: the request continues server-held state from the previous turn, which holds
    the tools and the earlier turns; it sends only the new turn's messages. Tools it declares
    anyway are checked."""
    missing = sorted(set(cast(list[str], truth.get("tools", []))) - set(declared))
    if missing and not (continued and not declared):
        return "tools_missing", f"Tools not declared: {', '.join(missing)}."
    for tool_call in earlier_tool_calls(truth, call, continued=continued):
        if not any(_answers(r, tool_call, by_name) for r in results):
            named = tool_call.get("id", tool_call["name"])
            return "tool_result_missing", f"No tool result for {named}."
    return None


def tool_facts(
    truth: Doc, call: int, declared: Sequence[str], results: Sequence[Result], by_name: bool
) -> Doc:
    """What the journal records about tools, for a scenario that declares tools only: the
    declared names, sorted and unique, and how many results answer a scripted tool call."""
    if "tools" not in truth:
        return {}
    names = sorted({name[:_MAX_NAME] for name in declared})[:MAX_TOOL_NAMES]
    matching = _matching(results, earlier_tool_calls(truth, call), by_name)
    return {"tools": names, "tool_results": matching}
