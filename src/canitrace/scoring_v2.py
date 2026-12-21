"""How rubric v2 evaluates its checks (ADR-0033, with ADR-0031 and issue #29).

Rubric v1's checks run per model call: a scenario with ``turns`` has one call span group per
turn, matched in start order, and a call check passes when every turn's spans match that turn's
reply. For ``agent.loop`` the tool checks run per tool call of the truth, matched to tool spans by
``gen_ai.tool.call.id`` or, without one, in start order, and the agent checks run on the root
agent span. A metric whose name differs between the convention versions the rubric reads has one
reading per version; either passes conformance. The duplicate checks count against the
scenario's and the mock journal's truths, and the identity checks read the resource and scope of
the call spans.

Like ``canitrace.scoring``, this reads no clock, no environment and no files. Notes never quote
tool arguments, tool results or messages.
"""

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

from canitrace.otlp import Point, Span, Value
from canitrace.rubric import manifest_api, tool_calls
from canitrace.runner.plan import SERVICE_NAME, SERVICE_NAME_ENV, mock_aliases
from canitrace.scoring import (
    MISSING,
    Evaluate,
    Repeat,
    Truth,
    Unreadable,
    Verdict,
    call_spans,
    common_attributes,
    measure,
    merge_streams,
    note,
    short,
    span_attribute,
    span_count,
    span_shape,
)

Doc = dict[str, Any]

OPERATION = "gen_ai.operation.name"
TOOL_CALL_ID = "gen_ai.tool.call.id"
_SHAPES = ("span_kind", "span_name", "span_status")
_HTTP_METHOD = ("http.request.method", "http.method")
_SERVER = ("server.address", "net.peer.name")
_URL = ("url.full", "http.url")


def _one_of(value: Value, names: frozenset[str] | set[str]) -> bool:
    """Whether an attribute value is one of the names; values that are not strings never are."""
    return isinstance(value, str) and value in names


def derived_truth(truth: Truth, agent_entrypoint: str) -> dict[str, Any]:
    """The scenario's truth with the keys the scorer derives from it (ADR-0033)."""
    derived = dict(truth)
    if "turns" in truth:
        derived["tool_calls"] = len(tool_calls(truth))
    if "agent_name" in truth:
        workflow = agent_entrypoint == "workflow"
        derived["agent_operation"] = "invoke_workflow" if workflow else "invoke_agent"
    return derived


def evaluator(rubric: Doc, truth: Truth, agent_entrypoint: str) -> Evaluate:
    """Evaluate one check of ``rubric`` on one repeat of a scenario with ``truth``."""
    context = _Context(rubric, derived_truth(truth, agent_entrypoint))
    return lambda check, repeat: _evaluate(check, repeat, context)


@dataclass(frozen=True)
class _Context:
    rubric: Doc
    truth: Truth


@dataclass(frozen=True)
class _Unit:
    """What one part of a check reads: the spans of one turn, one tool call or the agent, and
    the truth they must match. ``label`` names the part in notes; empty for the only part."""

    label: str
    spans: tuple[Span, ...]
    truth: Truth


@dataclass(frozen=True)
class _Spans:
    """A run's spans by what they are. Agent spans take precedence over tool spans, and both
    over call spans; ``others`` are the rest (HTTP spans, framework wrappers)."""

    all: tuple[Span, ...]
    calls: tuple[Span, ...]
    tools: tuple[Span, ...]
    agents: tuple[Span, ...]
    others: tuple[Span, ...]

    def roots(self) -> tuple[Span, ...]:
        """The agent spans under no other agent span."""
        index = _index(self.all)
        agents = {id(a) for a in self.agents}
        return tuple(
            a for a in self.agents if not any(id(p) in agents for p in _ancestors(a, index))
        )


def _markers(rubric: Doc, kind: str) -> list[Doc]:
    return cast(list[Doc], rubric.get(kind, {}).get("markers", []))


def _marked(span: Span, markers: Sequence[Doc]) -> bool:
    return any(
        m["attribute"] in span.attributes
        and ("value" not in m or span.attributes[m["attribute"]] == m["value"])
        for m in markers
    )


def _by_start(spans: Sequence[Span]) -> tuple[Span, ...]:
    return tuple(sorted(spans, key=lambda s: s.start))


def classify(spans: Sequence[Span], rubric: Doc, truth: Truth) -> _Spans:
    """Sort a run's spans into call, tool and agent spans by the rubric's markers."""
    agents = [s for s in spans if _marked(s, _markers(rubric, "agent_span"))]
    taken = {id(s) for s in agents}
    tools = [s for s in spans if id(s) not in taken and _marked(s, _markers(rubric, "tool_span"))]
    taken |= {id(s) for s in tools}
    calls = [s for s in call_spans(spans, rubric, truth) if id(s) not in taken]
    taken |= {id(s) for s in calls}
    others = [s for s in spans if id(s) not in taken]
    return _Spans(tuple(spans), _by_start(calls), _by_start(tools), _by_start(agents), (*others,))


# --- matching spans to the truth ----------------------------------------------------------


_END_TOLERANCE = 2_000_000
"""How far apart, in nanoseconds, two instrumentations' spans of one call may end (2 ms)."""


def _same_source(a: Span, b: Span) -> bool:
    """Whether two spans come from one instrumentation: the same scope in the same resource."""
    return a.scope == b.scope and a.resource == b.resource


def _same_call(span: Span, group: Sequence[Span], start: int, end: int) -> bool:
    """Whether ``span`` belongs to ``group``, which spans ``start`` to ``end``: it starts with
    it; or it overlaps it for more than half of the shorter of the two; or it starts inside it,
    ends within ``_END_TOLERANCE`` of its end, and no span of the group comes from its
    instrumentation.

    Spans of one call nest or overlap almost entirely; the spans of consecutive calls touch at
    most at their edges, where they can overlap by a fraction of a millisecond: the clocks of
    different processes (an eBPF sidecar's and the application's) disagree that much, and a
    JavaScript SDK takes the start from a millisecond clock and the end from a finer one. On a
    call of a few milliseconds the overlap rule is not enough: the SDK's start is rounded down to
    the millisecond and an eBPF sidecar sees the request only when it reaches the socket, so its
    span can start 1 to 2 ms later and cover less than half of the SDK's while both end within
    microseconds. The third rule takes such a span; because one instrumentation records one span
    per call, it never joins two spans of one instrumentation, so consecutive calls stay apart
    however short they are."""
    if span.start == start:
        return True
    shorter = min(span.end - span.start, end - start)
    if shorter <= 0:
        return start <= span.start < end
    if 2 * (min(span.end, end) - max(span.start, start)) > shorter:
        return True
    return (
        start <= span.start < end
        and abs(span.end - end) <= _END_TOLERANCE
        and not any(_same_source(span, s) for s in group)
    )


def turn_groups(calls: Sequence[Span]) -> list[tuple[Span, ...]]:
    """Call spans grouped by overlapping time, in start order: the model calls of an agent run
    one after another, while two instrumentations of one call nest or overlap or, on a short
    call, end together (``_same_call``)."""
    groups: list[list[Span]] = []
    start = end = 0
    for span in _by_start(calls):
        if groups and _same_call(span, groups[-1], start, end):
            groups[-1].append(span)
            end = max(end, span.end)
        else:
            groups.append([span])
            start, end = span.start, span.end
    return [tuple(g) for g in groups]


def _call_units(spans: _Spans, truth: Truth) -> list[_Unit]:
    turns = cast(list[Doc], truth.get("turns", []))
    if not turns:
        return [_Unit("", spans.calls, truth)]
    groups = turn_groups(spans.calls)
    return [
        _Unit(f"turn {n}", groups[n - 1] if n <= len(groups) else (), {**truth, **turn})
        for n, turn in enumerate(turns, 1)
    ]


def _tool_units(spans: _Spans, truth: Truth) -> list[_Unit]:
    calls = tool_calls(truth)
    ids = {c["id"] for c in calls if "id" in c}

    def carried(span: Span) -> str | None:
        value = span.attributes.get(TOOL_CALL_ID)
        return value if isinstance(value, str) else None

    used: set[int] = set()
    units: list[_Unit] = []
    for n, call in enumerate(calls, 1):
        matched = [s for s in spans.tools if "id" in call and carried(s) == call["id"]]
        if not matched:
            free = (s for s in spans.tools if id(s) not in used and carried(s) not in ids)
            matched = [s for s in (next(free, None),) if s is not None]
        used |= {id(s) for s in matched}
        known = {"tool_call_id": call["id"]} if "id" in call else {}
        units.append(
            _Unit(f"tool call {n}", tuple(matched), {**truth, "tool_name": call["name"], **known})
        )
    return units


def _units(check: Doc, spans: _Spans, truth: Truth) -> list[_Unit]:
    span = check.get("span", "call")
    if span == "tool":
        return _tool_units(spans, truth)
    if span == "agent":
        return [_Unit("", spans.roots(), truth)]
    return _call_units(spans, truth)


def _fold(units: Sequence[_Unit], verdicts: Sequence[Verdict]) -> Verdict:
    """One verdict over the parts of a check: a pass when every part passes; otherwise the
    first part that does not, named. Some parts missing and others not is a fail."""
    if not verdicts:
        return MISSING
    if len(verdicts) == 1:
        return verdicts[0]
    outcomes = {v.outcome for v in verdicts}
    if outcomes == {"pass"}:
        return verdicts[0]
    if outcomes == {"missing"}:
        return MISSING
    for unit, verdict in zip(units, verdicts, strict=True):
        if verdict.outcome != "pass":
            outcome = "error" if verdict.outcome == "error" else "fail"
            return Verdict(outcome, note(f"{unit.label}: {verdict.observed or verdict.outcome}"))
    raise AssertionError("unreachable")


# --- span probes --------------------------------------------------------------------------


def _attribute(check: Doc, spans: _Spans, truth: Truth) -> tuple[Verdict, Verdict]:
    probe: Doc = check["probe"]
    extra: dict[str, object] = {}
    if "value" in probe["expect"]:
        # A fixed value is read like a truth value that every subject shares.
        extra = {"value": probe["expect"]["value"]}
        probe = {**probe, "expect": {"truth": "value"}}
    units = _units(check, spans, truth)
    # Only call checks report an attribute found on another kind of span (rubric v1's rule);
    # tool and agent spans legitimately carry the names call spans carry, and the reverse.
    others = spans.others if check.get("span", "call") == "call" else ()
    verdicts = [
        span_attribute((*others, *u.spans), u.spans, probe, {**u.truth, **extra}) for u in units
    ]
    capability = _fold(units, [v[0] for v in verdicts])
    return capability, _fold(units, [v[1] for v in verdicts])


def _shape(check: Doc, spans: _Spans, truth: Truth) -> Verdict:
    units = _units(check, spans, truth)
    return _fold(units, [span_shape(u.spans, check["probe"], u.truth) for u in units])


def _count(check: Doc, spans: _Spans, truth: Truth) -> Verdict:
    span = check.get("span", "call")
    expect: Doc = check["probe"]["expect"]
    if span == "call":
        return span_count(spans.calls, truth)
    if span == "tool":
        found, wanted = len(spans.tools), cast(int, truth["tool_calls"])
        what = "tool span" if found == 1 else "tool spans"
        outcome = "pass" if found == wanted else "fail"
        noun = "tool call" if wanted == 1 else "tool calls"
        return Verdict(outcome, f"{found} {what} for {wanted} {noun}") if found else MISSING
    found, wanted = len(spans.roots()), cast(int, expect["value"])
    if not found:
        return MISSING
    what = "root agent span" if found == 1 else "root agent spans"
    if found == wanted:
        return Verdict("pass", f"{found} {what}")
    return Verdict("fail", f"{found} {what}, expected {wanted}")


def _index(spans: Sequence[Span]) -> dict[tuple[str, str], Span]:
    return {(s.trace_id, s.span_id): s for s in spans if s.span_id}


def _ancestors(span: Span, index: Mapping[tuple[str, str], Span]) -> Iterator[Span]:
    seen: set[tuple[str, str]] = set()
    key = (span.trace_id, span.parent_span_id)
    while key[1] and key in index and key not in seen:
        seen.add(key)
        parent = index[key]
        yield parent
        key = (parent.trace_id, parent.parent_span_id)


def _tree(spans: _Spans) -> Verdict:
    """agent.tree: one root agent span, and every call and tool span in its trace below it."""
    if not spans.agents:
        return MISSING
    roots = spans.roots()
    if len(roots) != 1:
        return Verdict("fail", f"{len(roots)} root agent spans, expected 1")
    root = roots[0]
    if not spans.calls:
        return Verdict("fail", f"no call span under {short(root.name)}")
    index = _index(spans.all)
    for kind, members in (("call", spans.calls), ("tool", spans.tools)):
        for span in members:
            if span.trace_id != root.trace_id:
                return Verdict("fail", note(f"{kind} span {short(span.name)} in another trace"))
            if not any(a is root for a in _ancestors(span, index)):
                where = f"{kind} span {short(span.name)} not under {short(root.name)}"
                return Verdict("fail", note(where))
    calls, tools = len(spans.calls), len(spans.tools)
    return Verdict("pass", note(f"{calls} call and {tools} tool spans under {short(root.name)}"))


# --- metric readings ----------------------------------------------------------------------


def _operations(rubric: Doc) -> frozenset[str]:
    """The operation names that mark tool and agent spans: data points with one of them never
    count as a model call (ADR-0033)."""
    markers = [*_markers(rubric, "tool_span"), *_markers(rubric, "agent_span")]
    return frozenset(m["value"] for m in markers if m["attribute"] == OPERATION and "value" in m)


def _selected(streams: Sequence[Point], measured: Doc, truth: Truth) -> list[Point]:
    found = [p for p in streams if p.metric == measured["metric"]]
    if "filter" not in measured:
        return found
    wanted = measured["filter"].get("value", truth.get(measured["filter"].get("truth", "")))
    return [p for p in found if p.attributes.get(measured["filter"]["attribute"]) == wanted]


def _difference(points: Sequence[Point], expect: Doc, truth: Truth) -> str | None:
    if "sum" not in expect:
        return measure(points, expect, truth)
    total = sum((p.sum if p.sum is not None else p.value) or 0 for p in points)
    shown = int(total) if isinstance(total, float) and total.is_integer() else total
    return (
        None
        if total == truth[expect["sum"]]
        else f"sum {short(shown)}, expected {truth[expect['sum']]}"
    )


def _form(points: Sequence[Point], measured: Doc) -> list[str]:
    """How the data points differ from the reading's instrument, unit and attributes."""
    name: str = measured["metric"]
    problems: list[str] = []
    instruments = sorted({p.instrument for p in points})
    if instruments != [measured["instrument"]]:
        problems.append(f"{name} is {'/'.join(instruments)}, expected {measured['instrument']}")
    units = sorted({p.unit for p in points})
    if units != [measured["unit"]]:
        problems.append(f"{name} unit {short('/'.join(units))}, expected {short(measured['unit'])}")
    absent = sorted(set(measured["required_attributes"]) - common_attributes(points))
    if absent:
        problems.append(f"{name} points lack {', '.join(absent)}")
    return problems


def _readings(check: Doc, points: Sequence[Point], context: _Context) -> tuple[Verdict, Verdict]:
    """Capability: the values of any reading. Conformance: the values and the exact form of any
    reading. The note names the version whose reading matched."""
    calls = check.get("span", "call") == "call"
    excluded = _operations(context.rubric) if calls else frozenset[str]()
    streams = [
        p for p in merge_streams(points) if not _one_of(p.attributes.get(OPERATION), excluded)
    ]
    capability: Verdict | None = None
    conformance: Verdict | None = None
    value_problems: list[str] = []
    form_problems: list[str] = []
    for reading in check["probe"]["readings"]:
        values: list[str] = []
        forms: list[str] = []
        present = False
        first: Point | None = None
        for measured in reading["measures"]:
            selected = _selected(streams, measured, context.truth)
            if not selected:
                values.append(f"{measured['metric']}: none")
                continue
            present = True
            first = first or selected[0]
            difference = _difference(selected, measured["expect"], context.truth)
            if difference:
                values.append(f"{measured['metric']}: {difference}")
            forms += _form(selected, measured)
        if not present or first is None:
            continue
        version: str = reading["semconv"]
        observed = note(f"{reading['measures'][0]['metric']} {first.instrument} ({version})")
        if not values and capability is None:
            capability = Verdict("pass", observed)
        if not values and not forms and conformance is None:
            name = reading["measures"][0]["metric"]
            conformance = Verdict(
                "pass", note(f"{name} {reading['measures'][0]['instrument']} ({version})")
            )
        value_problems += values
        form_problems += forms + values
    if capability is None and not value_problems and not form_problems:
        return MISSING, MISSING
    capability = capability or Verdict("fail", note(value_problems[0]))
    conformance = conformance or Verdict("fail", note(form_problems[0]))
    return capability, conformance


# --- duplicates (ADR-0031) ----------------------------------------------------------------

NOTHING_TO_INSPECT = Verdict("not_applicable", "nothing to inspect")
"""dup.http_span or dup.propagation on a run that recorded no span at all: a setup that records
nothing has nothing to duplicate, so the check neither passes nor fails and earns it no pass
(ADR-0031, amended 2026-12-17). A setup that records spans is scored as before, with or without
HTTP spans or headers of its own, so every setup that records something is scored on the same
checks. The other duplicate checks report missing without spans or metrics, as every check
does."""


def _to_mock(span: Span, hosts: frozenset[str]) -> bool:
    for name in _SERVER:
        if _one_of(span.attributes.get(name), hosts):
            return True
    for name in _URL:
        url = span.attributes.get(name)
        if isinstance(url, str) and urlsplit(url).hostname in hosts:
            return True
    return False


def _http_spans(spans: _Spans, repeat: Repeat) -> Verdict:
    if isinstance(repeat.journal, Unreadable):
        return Verdict("error", note(f"mock journal {repeat.journal.reason}"))
    hosts = frozenset(mock_aliases(manifest_api(repeat.manifest["scenario"])))
    http = [
        s
        for s in spans.others
        if s.kind == "CLIENT"
        and any(m in s.attributes for m in _HTTP_METHOD)
        and _to_mock(s, hosts)
    ]
    if not spans.all:
        return NOTHING_TO_INSPECT
    requests = len(repeat.journal)
    noun = "request" if requests == 1 else "requests"
    what = "HTTP span" if len(http) == 1 else "HTTP spans"
    outcome = "pass" if len(http) <= requests else "fail"
    return Verdict(outcome, f"{len(http)} {what} for {requests} {noun}")


def _propagation(repeat: Repeat) -> Verdict:
    if isinstance(repeat.journal, Unreadable):
        return Verdict("error", note(f"mock journal {repeat.journal.reason}"))
    if not repeat.journal:
        return MISSING
    if not isinstance(repeat.spans, Unreadable) and not repeat.spans:
        return NOTHING_TO_INSPECT
    counts: list[int] = []
    for entry in repeat.journal:
        headers = cast(Doc, entry.get("request") or {}).get("propagation_headers")
        if not isinstance(headers, dict):
            return Verdict("error", "the mock journal has no header counts; measure again")
        count = cast(Doc, headers).get("traceparent", 0)
        counts.append(count if isinstance(count, int) else 0)
    worst = max(counts)
    if worst <= 1:
        return Verdict("pass", f"at most {worst} traceparent per request")
    request = counts.index(worst) + 1
    return Verdict("fail", f"request {request} carries {worst} traceparent headers")


def _export(spans: Sequence[Span]) -> Verdict:
    if not spans:
        return MISSING
    exported = Counter((s.trace_id, s.span_id) for s in spans if s.trace_id and s.span_id)
    twice = [c for c in exported.values() if c > 1]
    if not twice:
        return Verdict("pass", "each span exported once")
    noun = "span" if len(twice) == 1 else "spans"
    return Verdict("fail", f"{len(twice)} {noun} exported up to {max(twice)} times")


def _by_origin(points: Sequence[Point]) -> list[Point]:
    """Streams merged as ``merge_streams`` does, but kept apart by scope and resource, so two
    pipelines that record the same stream are two streams."""
    origins: dict[str, list[Point]] = {}
    for point in points:
        key = json.dumps([point.scope, sorted(point.resource.items())], default=str)
        origins.setdefault(key, []).append(point)
    return [p for _, group in sorted(origins.items()) for p in merge_streams(group)]


def _metric_duplicates(points: Sequence[Point], probe: Doc, context: _Context) -> Verdict:
    """Histogram data points per operation, and token counters, against the truth: more data
    points than operations, or a counter at a multiple of the true total, is a duplicate."""
    streams = [p for p in _by_origin(points) if p.metric.startswith("gen_ai.")]
    if not streams:
        return MISSING
    truth = context.truth
    tool_operations = {m["value"] for m in _markers(context.rubric, "tool_span") if "value" in m}
    agent_operations = {m["value"] for m in _markers(context.rubric, "agent_span") if "value" in m}

    def operations(point: Point) -> tuple[int, str]:
        operation = point.attributes.get(OPERATION)
        if point.metric.startswith("gen_ai.execute_tool.") or _one_of(operation, tool_operations):
            return cast(int, truth.get("tool_calls", 0)), "tool call"
        if "invoke_agent" in point.metric or _one_of(operation, agent_operations):
            return 1, "agent run"
        return cast(int, truth["calls"]), "call"

    totals: dict[tuple[str, str, str], tuple[int, Point]] = {}
    for point in streams:
        if point.instrument != "histogram":
            continue
        attributes = point.attributes
        key = (
            point.metric,
            str(attributes.get(OPERATION)),
            str(attributes.get("gen_ai.token.type")),
        )
        total = totals.get(key, (0, point))[0]
        totals[key] = (total + (point.count or 0), point)
    for (metric, _, _), (total, point) in sorted(totals.items(), key=lambda item: item[0]):
        expected, noun = operations(point)
        if expected and total > expected:
            plural = noun if expected == 1 else f"{noun}s"
            return Verdict("fail", note(f"{metric}: {total} data points for {expected} {plural}"))
    counters = cast(Mapping[str, str], probe.get("counters", {}))
    for metric, key in sorted(counters.items()):
        selected = [p for p in streams if p.metric == metric and p.instrument == "sum"]
        true_total = truth.get(key)
        if not selected or not isinstance(true_total, int) or true_total <= 0:
            continue
        total = sum(p.value or 0 for p in selected)
        if total >= 2 * true_total and total % true_total == 0:
            times = int(total // true_total)
            return Verdict("fail", note(f"{metric}: {short(total)}, {times} times the {key}"))
    names = len({p.metric for p in streams})
    return Verdict(
        "pass", f"{names} GenAI {'metric' if names == 1 else 'metrics'}, once per operation"
    )


# --- identity (issue #29) -----------------------------------------------------------------


def _service_name(spans: _Spans, manifest: Doc) -> Verdict:
    if not spans.calls:
        return MISSING
    configured = cast(Mapping[str, Value], manifest["layer"]["config"]).get(SERVICE_NAME_ENV)
    expected = SERVICE_NAME if configured is None else str(configured)
    for span in spans.calls:
        found = span.resource.get("service.name")
        if found != expected:
            shown = "none" if found is None else short(found)
            return Verdict("fail", note(f"service.name {shown}, expected {short(expected)}"))
    return Verdict("pass", note(f"service.name {short(expected)}"))


def _scope_name(spans: _Spans) -> Verdict:
    if not spans.calls:
        return MISSING
    for span in spans.calls:
        if not span.scope:
            where = (
                "; otel.scope.name on the resource" if "otel.scope.name" in span.resource else ""
            )
            return Verdict("fail", note(f"no scope name on {short(span.name)}{where}"))
    return Verdict("pass", note(f"scope {short(spans.calls[0].scope)}"))


# --- dispatch -----------------------------------------------------------------------------


def _error(signal: str, unreadable: Unreadable) -> tuple[Verdict, Verdict]:
    failed = Verdict("error", note(f"{signal} {unreadable.reason}"))
    return failed, failed


def _evaluate(check: Doc, repeat: Repeat, context: _Context) -> tuple[Verdict, Verdict]:
    probe: Doc = check["probe"]
    kind: str = probe["type"]
    uses_metrics = kind == "metric_readings" or (kind == "duplicates" and probe["of"] == "metric")
    if uses_metrics:
        if isinstance(repeat.points, Unreadable):
            return _error("metrics", repeat.points)
        if kind == "metric_readings":
            return _readings(check, repeat.points, context)
        verdict = _metric_duplicates(repeat.points, probe, context)
        return verdict, verdict
    if kind == "duplicates" and probe["of"] == "propagation":
        verdict = _propagation(repeat)
        return verdict, verdict
    if isinstance(repeat.spans, Unreadable):
        return _error("traces", repeat.spans)
    spans = classify(repeat.spans, context.rubric, context.truth)
    if kind == "span_attribute":
        return _attribute(check, spans, context.truth)
    if kind in _SHAPES:
        verdict = _shape(check, spans, context.truth)
    elif kind == "span_count":
        verdict = _count(check, spans, context.truth)
    elif kind == "span_tree":
        verdict = _tree(spans)
    elif kind == "service_name":
        verdict = _service_name(spans, repeat.manifest)
    elif kind == "scope_name":
        verdict = _scope_name(spans)
    elif probe["of"] == "http_span":
        verdict = _http_spans(spans, repeat)
    elif probe["of"] == "export":
        verdict = _export(repeat.spans)
    else:
        raise ValueError(f"rubric v2 cannot evaluate a {kind} probe")
    return verdict, verdict
