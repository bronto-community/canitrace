"""Rubric v2's checks (ADR-0033, ADR-0031, issue #29) on synthetic telemetry.

Each check is shown passing, failing and not applicable, and under both convention versions where
their names differ (the metrics). The telemetry follows the shapes the instrumentations named in
ADR-0033 emit: an invoke_agent root, chat spans per model call and execute_tool spans per tool.
"""

import copy
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest

from canitrace.documents import DocumentError, validate
from canitrace.otlp import Span, read_spans
from canitrace.rubric import checks_for, load_rubric, load_scenario, rubric_of, scenario_versions
from canitrace.scoring import Repeat, ScoringError, score
from canitrace.scoring_v2 import classify, derived_truth, turn_groups
from tests import otlp_build as b
from tests.test_scoring import COMMIT, conformant_metrics, conformant_span, evidence_index
from tests.test_scoring import manifest as v1_manifest

Doc = dict[str, Any]
RUBRIC = load_rubric("2")
MODEL, ANSWERED = "mock-chat", "mock-chat-2026-12-01"
AGENT, ROOT = "weather_agent", "a000000000000001"
CALLS = (("get_weather", "call_canitrace_1"), ("get_time", "call_canitrace_2"))
TURNS = (
    ("chatcmpl-canitrace-agent-1", ["tool_calls"], 83, 18),
    ("chatcmpl-canitrace-agent-2", ["tool_calls"], 117, 16),
    ("chatcmpl-canitrace-agent-3", ["stop"], 150, 12),
)
COMMON = {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "openai"}
MS = 1_000_000

# --- telemetry of an agent run ------------------------------------------------------------


def chat_span(turn: int, *, changes: Mapping[str, object] | None = None, **kw: Any) -> Doc:
    """The chat span of turn 1, 2 or 3, under the agent span, 1 s apart."""
    response_id, finish, tokens_in, tokens_out = TURNS[turn - 1]
    attrs: dict[str, object] = {
        **COMMON,
        "gen_ai.request.model": MODEL,
        "gen_ai.response.model": ANSWERED,
        "gen_ai.response.id": response_id,
        "gen_ai.response.finish_reasons": finish,
        "gen_ai.usage.input_tokens": tokens_in,
        "gen_ai.usage.output_tokens": tokens_out,
    }
    attrs |= changes or {}
    at = turn * 1000 * MS
    place: dict[str, Any] = {"span_id": f"c00000000000000{turn}", "parent": ROOT}
    place |= {"start": at, "end": at + 400 * MS} | kw
    return b.span(f"chat {MODEL}", {k: v for k, v in attrs.items() if v is not None}, **place)


def tool_span(n: int, *, changes: Mapping[str, object] | None = None, **kw: Any) -> Doc:
    """The span of tool call 1 or 2, between the chat spans."""
    name, call_id = CALLS[n - 1]
    attrs: dict[str, object] = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        "gen_ai.tool.call.id": call_id,
        "gen_ai.tool.type": "function",
    }
    attrs |= changes or {}
    at = n * 1000 * MS + 500 * MS
    place: dict[str, Any] = {"span_id": f"d00000000000000{n}", "parent": ROOT, "kind": b.INTERNAL}
    place |= {"start": at, "end": at + 50 * MS} | kw
    return b.span(
        f"execute_tool {name}", {k: v for k, v in attrs.items() if v is not None}, **place
    )


def agent_span(*, changes: Mapping[str, object] | None = None, **kw: Any) -> Doc:
    attrs: dict[str, object] = {
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": AGENT,
        "gen_ai.usage.input_tokens": 350,
        "gen_ai.usage.output_tokens": 46,
    }
    attrs |= changes or {}
    name = kw.pop("name", f"invoke_agent {AGENT}")
    place: dict[str, Any] = {"span_id": ROOT, "kind": b.INTERNAL, "start": 0, "end": 4000 * MS}
    place |= kw
    return b.span(name, {k: v for k, v in attrs.items() if v is not None}, **place)


def http_span(turn: int, host: str = "mock") -> Doc:
    at = turn * 1000 * MS
    return b.span(
        "POST",
        {"http.request.method": "POST", "server.address": host, "server.port": 8080},
        span_id=f"e00000000000000{turn}",
        parent=f"c00000000000000{turn}",
        start=at + 10 * MS,
        end=at + 390 * MS,
    )


def agent_run() -> list[Doc]:
    return [
        agent_span(),
        chat_span(1),
        tool_span(1),
        chat_span(2),
        tool_span(2),
        chat_span(3),
        *(http_span(t) for t in (1, 2, 3)),
    ]


def genai_metrics(calls: int = 3, tools: int = 2, tokens: tuple[int, int] = (350, 46)) -> Doc:
    """semantic-conventions-genai v0.1.0: inference duration, token counters, tool duration."""
    text = COMMON | {"gen_ai.token.modality": "text"}
    tool_points = [({"gen_ai.tool.name": n}, 1, 0.05) for n, _ in CALLS[:tools]]
    return {
        "duration": b.histogram("gen_ai.client.inference.duration", "s", [(COMMON, calls, 1.2)]),
        "input": b.counter(
            "gen_ai.client.inference.usage.input_tokens", "{token}", [(text, tokens[0])]
        ),
        "output": b.counter(
            "gen_ai.client.inference.usage.output_tokens", "{token}", [(text, tokens[1])]
        ),
        "tool": b.histogram("gen_ai.execute_tool.duration", "s", tool_points),
    }


def v141_metrics(calls: int = 3, tools: int = 2) -> Doc:
    """semconv 1.41.0: one duration histogram for every operation, token usage by type."""
    tool = {"gen_ai.operation.name": "execute_tool", "gen_ai.provider.name": "openai"}
    return {
        "duration": b.histogram(
            "gen_ai.client.operation.duration", "s", [(COMMON, calls, 1.2), (tool, tools, 0.1)]
        ),
        "usage": b.histogram(
            "gen_ai.client.token.usage",
            "{token}",
            [
                (COMMON | {"gen_ai.token.type": "input"}, calls, 350.0),
                (COMMON | {"gen_ai.token.type": "output"}, calls, 46.0),
            ],
        ),
    }


def metrics_of(metrics: Mapping[str, Doc]) -> bytes:
    return b.metrics(list(metrics.values()))


def journal(requests: int = 3, traceparent: int | None = 1) -> bytes:
    lines: list[str] = []
    for seq in range(1, requests + 1):
        facts: Doc = {"header_names": ["content-type"]}
        if traceparent is not None:
            facts["propagation_headers"] = {
                "baggage": 0,
                "traceparent": traceparent,
                "tracestate": 0,
            }
        entry = {"expected": True, "request": facts, "seq": seq, "violation": None}
        lines.append(json.dumps(entry, sort_keys=True))
    return "".join(f"{line}\n" for line in lines).encode()


# --- scoring ------------------------------------------------------------------------------


def manifest(scenario: str, index: int, of: int, api: str | None, config: Doc | None) -> Doc:
    doc = v1_manifest(scenario, index, of)
    if api:
        doc["scenario"]["api"] = api
    if config is not None:
        doc["layer"]["config"] = config
    return doc


def run(
    scenario: str = "agent.loop",
    traces: bytes | None = None,
    metrics: bytes | None = None,
    log: bytes | None = None,
    *,
    repeats: int = 1,
    api: str | None = None,
    config: Doc | None = None,
    rubric: Doc = RUBRIC,
    **kw: Any,
) -> Doc:
    built: list[Repeat] = []
    for index in range(repeats):
        doc = manifest(scenario, index, repeats, api, config)
        idx = evidence_index(doc, traces, metrics)
        built.append(Repeat.from_otlp(doc, idx, traces, metrics, log))
    return score(built, rubric=rubric, scorer_version="0.0.0", scorer_commit=COMMIT, **kw)


def agent(
    spans: Sequence[Doc] | None = None,
    metrics: Mapping[str, Doc] | None = None,
    log: bytes | None = None,
    **kw: Any,
) -> Doc:
    traces = b.traces_from(*(agent_run() if spans is None else spans))
    found = genai_metrics() if metrics is None else metrics
    return run("agent.loop", traces, metrics_of(found), journal() if log is None else log, **kw)


def checks(result: Doc) -> dict[str, Doc]:
    return {c["id"]: c for c in result["checks"]}


def outcome(result: Doc, check_id: str) -> tuple[str, str | None]:
    check = checks(result)[check_id]
    conformance = check["conformance"]
    return check["capability"]["outcome"], conformance and conformance["outcome"]


def observed(result: Doc, check_id: str, axis: str = "capability") -> str:
    return checks(result)[check_id][axis].get("observed", "")


def passing(result: Doc) -> set[str]:
    return {c for c in checks(result) if outcome(result, c) in (("pass", "pass"), ("pass", None))}


def replaced(spans: list[Doc], position: int, span: Doc) -> list[Doc]:
    return [span if i == position else s for i, s in enumerate(spans)]


# --- the rubric ---------------------------------------------------------------------------


def test_rubric_2_loads_next_to_rubric_1() -> None:
    assert (RUBRIC["version"], RUBRIC["semconv"], RUBRIC["semconv_also"]) == (
        "2",
        "genai-0.1.0",
        ["1.41.0"],
    )
    families: dict[str, int] = {}
    for check in RUBRIC["checks"]:
        family = check["id"].split(".")[0]
        families[family] = families.get(family, 0) + 1
    assert families == {
        "agent": 8,
        "call": 6,
        "dup": 5,
        "error": 1,
        "metric": 3,
        "resource": 1,
        "scope": 1,
        "span": 3,
        "tool": 7,
        "usage": 3,
    }
    v1 = {c["id"] for c in load_rubric("1")["checks"]}
    v2 = {c["id"] for c in RUBRIC["checks"]}
    assert v1 - v2 == {"span.single"}  # replaced by dup.call_span (ADR-0031)
    assert len(load_rubric("1")["checks"]) == 16


def test_every_scenario_has_rubric_2_checks() -> None:
    for scenario_id in scenario_versions():
        assert checks_for(RUBRIC, scenario_id), scenario_id
    tools = {c["id"] for c in checks_for(RUBRIC, "tool.call")}
    assert not {c for c in tools if c.startswith(("tool.", "agent."))}  # call-level only


def test_metric_readings_name_both_versions() -> None:
    for check in RUBRIC["checks"]:
        if check["probe"]["type"] == "metric_readings":
            versions = [r["semconv"] for r in check["probe"]["readings"]]
            assert versions == ["genai-0.1.0", "1.41.0"], check["id"]


def _raw() -> Doc:
    return copy.deepcopy(RUBRIC)


def _check(doc: Doc, check_id: str) -> Doc:
    return next(c for c in doc["checks"] if c["id"] == check_id)


def _reading_of_unknown_version(doc: Doc) -> None:
    _check(doc, "metric.token_usage")["probe"]["readings"][1]["semconv"] = "1.40.0"


def _two_readings_of_one_version(doc: Doc) -> None:
    _check(doc, "metric.token_usage")["probe"]["readings"][1]["semconv"] = "genai-0.1.0"


def _tool_spans_without_markers(doc: Doc) -> None:
    del doc["tool_span"]


def _target_also(doc: Doc) -> None:
    doc["semconv_also"] = ["genai-0.1.0"]


def _fixed_count_on_calls(doc: Doc) -> None:
    _check(doc, "dup.call_span")["probe"]["expect"] = {"value": 1}


def _counters_off_metrics(doc: Doc) -> None:
    _check(doc, "dup.export")["probe"]["counters"] = {"m": "input_tokens"}


def _unknown_span_kind(doc: Doc) -> None:
    _check(doc, "tool.name")["span"] = "workflow"


def _marker_without_source(doc: Doc) -> None:
    del doc["agent_span"]["markers"][0]["source"]


def _tree_on_tool_spans(doc: Doc) -> None:
    _check(doc, "agent.tree")["span"] = "tool"


@pytest.mark.parametrize(
    "mutate",
    [
        _reading_of_unknown_version,
        _two_readings_of_one_version,
        _tool_spans_without_markers,
        _target_also,
        _fixed_count_on_calls,
        _counters_off_metrics,
        _unknown_span_kind,
        _marker_without_source,
        _tree_on_tool_spans,
    ],
)
def test_invalid_rubric_2_is_rejected(mutate: Callable[[Doc], None]) -> None:
    doc = _raw()
    validate(doc)
    mutate(doc)
    with pytest.raises(DocumentError):
        validate(doc)


def test_derived_truth() -> None:
    truth = load_scenario("agent.loop", 1)["truth"]
    assert derived_truth(truth, "agent")["tool_calls"] == 2
    assert derived_truth(truth, "agent")["agent_operation"] == "invoke_agent"
    assert derived_truth(truth, "workflow")["agent_operation"] == "invoke_workflow"
    assert "agent_operation" not in derived_truth(load_scenario("tool.call", 1)["truth"], "agent")


# --- an agent run that follows the conventions --------------------------------------------


def test_conformant_agent_run_passes_every_check_under_v0_1_0() -> None:
    result = agent()
    assert result["inputs"]["rubric"] == "2"
    assert result["inputs"]["semconv"] == "genai-0.1.0"
    assert passing(result) == set(checks(result))
    assert observed(result, "metric.operation_duration", "conformance") == (
        "gen_ai.client.inference.duration histogram (genai-0.1.0)"
    )
    assert observed(result, "metric.tool_duration").endswith("(genai-0.1.0)")


def test_conformant_agent_run_passes_every_check_under_1_41_0() -> None:
    result = agent(metrics=v141_metrics())
    assert passing(result) == set(checks(result))
    for check_id in ("metric.operation_duration", "metric.token_usage", "metric.tool_duration"):
        assert observed(result, check_id, "conformance").endswith("(1.41.0)"), check_id


def test_scoring_is_deterministic() -> None:
    assert agent(repeats=2) == agent(repeats=2)


# --- call checks per turn -----------------------------------------------------------------


def test_finish_reason_of_a_tool_turn_is_checked_per_turn() -> None:
    spans = replaced(
        agent_run(), 3, chat_span(2, changes={"gen_ai.response.finish_reasons": ["stop"]})
    )
    result = agent(spans)
    assert outcome(result, "call.finish_reasons") == ("fail", "fail")
    assert observed(result, "call.finish_reasons").startswith("turn 2: ")


def test_tool_turn_finish_reason_in_the_conventions_form_passes() -> None:
    normalised = {"gen_ai.response.finish_reasons": ["tool_call"]}
    spans = replaced(agent_run(), 1, chat_span(1, changes=normalised))
    assert outcome(agent(spans), "call.finish_reasons") == ("pass", "pass")


def test_an_attribute_missing_on_one_turn_fails_and_on_all_is_missing() -> None:
    spans = replaced(agent_run(), 5, chat_span(3, changes={"gen_ai.usage.input_tokens": None}))
    result = agent(spans)
    assert outcome(result, "usage.input_tokens") == ("fail", "fail")
    assert observed(result, "usage.input_tokens") == "turn 3: missing"
    no_ids = {"gen_ai.response.id": None}
    every = [
        chat_span(t, changes=no_ids) if s["spanId"] == f"c00000000000000{t}" else s
        for s in agent_run()
        for t in (int(s["spanId"][-1]),)
    ]
    assert outcome(agent(every), "call.response_id") == ("missing", "missing")


def test_turns_without_call_spans_are_named() -> None:
    spans = [s for s in agent_run() if s["spanId"] != "c000000000000003"]
    result = agent(spans)
    assert outcome(result, "span.name") == ("fail", "fail")
    assert observed(result, "span.name") == "turn 3: missing"
    assert outcome(result, "dup.call_span") == ("fail", None)


def test_two_instrumentations_of_each_call_keep_turns_apart() -> None:
    """A framework span over a provider SDK's span: per-turn checks still match each turn,
    and dup.call_span reports the duplicate (ADR-0031)."""
    inner = [
        chat_span(
            t,
            span_id=f"f00000000000000{t}",
            parent=f"c00000000000000{t}",
            start=t * 1000 * MS + 5 * MS,
            end=t * 1000 * MS + 395 * MS,
        )
        for t in (1, 2, 3)
    ]
    result = agent([*agent_run(), *inner])
    assert outcome(result, "dup.call_span") == ("fail", None)
    assert observed(result, "dup.call_span") == "6 spans for 3 calls"
    assert outcome(result, "call.response_id") == ("pass", "pass")
    assert outcome(result, "usage.output_tokens") == ("pass", "pass")


def test_turn_groups_follow_overlap() -> None:
    def at(start: int, end: int) -> Span:
        return Span("chat", "CLIENT", "UNSET", {}, start=start, end=end)

    first, nested, second, same_start = at(0, 10), at(2, 8), at(10, 20), at(10, 12)
    groups = turn_groups([second, nested, first, same_start])
    assert groups == [(first, nested), (second, same_start)]


def test_turn_groups_tolerate_clock_skew_between_processes() -> None:
    """An eBPF sidecar's span of the second call can start a fraction of a millisecond before
    the application's span of the first call ends: different clocks (measured: 0.05 ms in 42 ms)."""

    def at(start: float, end: float) -> Span:
        return Span("chat", "CLIENT", "UNSET", {}, start=int(start * MS), end=int(end * MS))

    sdk_1, obi_1 = at(0, 20.64), at(3.5, 9.69)
    obi_2, sdk_2 = at(20.59, 62.96), at(21.83, 65.8)
    groups = turn_groups([sdk_2, obi_2, obi_1, sdk_1])
    assert groups == [(sdk_1, obi_1), (obi_2, sdk_2)]
    # A Node SDK's consecutive calls, measured: the second starts at a whole millisecond.
    first, second = at(0, 23.16), at(23, 28.65)
    assert turn_groups([first, second]) == [(first,), (second,)]


SDK_SOURCE = {"scope": "com.anthropic.sdk.typescript", "resource": {"service.name": "driver"}}
OBI_SOURCE = {"scope": "", "resource": {"service.name": "driver", "service.instance.id": "obi:1"}}


def timed(source: Mapping[str, Any], start: float, end: float) -> Span:
    """A call span from ``source`` running from ``start`` to ``end`` milliseconds."""
    return Span("chat", "CLIENT", "UNSET", {}, start=int(start * MS), end=int(end * MS), **source)


def test_turn_groups_take_a_short_call_seen_late_by_an_ebpf_sidecar() -> None:
    """anthropic-node under OBI, agent.loop, measured (evidence 31c155e7): the SDK starts its
    span at a whole millisecond and OBI sees the request 1 to 4 ms later. On the 2 ms second call
    OBI's span here ends 1.2 ms after the SDK's (measured 0.01 ms before; shifted as on a CI
    runner), so it overlaps it by less than half and the overlap rule alone made it a turn."""
    sdk_1, obi_1 = timed(SDK_SOURCE, 0, 27.058), timed(OBI_SOURCE, 14.424, 25.486)
    sdk_2, obi_2 = timed(SDK_SOURCE, 29, 34.289), timed(OBI_SOURCE, 33.369, 35.48)
    sdk_3, obi_3 = timed(SDK_SOURCE, 35, 80.568), timed(OBI_SOURCE, 38.114, 80.322)
    groups = turn_groups([obi_3, sdk_3, obi_2, sdk_2, obi_1, sdk_1])
    assert groups == [(sdk_1, obi_1), (sdk_2, obi_2), (sdk_3, obi_3)]
    # The same timings from one instrumentation are two calls: it records one span per call.
    late = timed(SDK_SOURCE, 33.369, 35.48)
    assert turn_groups([sdk_2, late]) == [(sdk_2,), (late,)]


def test_turn_groups_keep_consecutive_calls_of_one_instrumentation_apart() -> None:
    # Touching at the edges, as a Node SDK's calls do (measured: 0.16 ms of overlap).
    first, second = timed(SDK_SOURCE, 0, 23.16), timed(SDK_SOURCE, 23, 28.65)
    assert turn_groups([first, second]) == [(first,), (second,)]
    # A short next call that starts inside the first and ends within 2 ms of its end.
    short = timed(SDK_SOURCE, 23, 24.5)
    assert turn_groups([short, first]) == [(first,), (short,)]
    # Only another instrumentation's span with that timing is taken as the same call.
    other = timed(OBI_SOURCE, 23, 24.5)
    assert turn_groups([other, first]) == [(first, other)]
    # And not when it ends further from the group's end than the tolerance.
    longer = timed(OBI_SOURCE, 23, 25.5)
    assert turn_groups([longer, first]) == [(first,), (longer,)]


def test_tool_call_scenario_scores_call_checks_only() -> None:
    """tool.call: the application runs the tool; tool spans may appear but are not scored."""
    truth = load_scenario("tool.call", 1)["truth"]
    spans: list[Doc] = []
    for turn, reply in enumerate(truth["turns"], 1):
        changes = {
            "gen_ai.response.id": reply["response_id"],
            "gen_ai.response.finish_reasons": reply["finish_reasons"],
            "gen_ai.usage.input_tokens": reply["input_tokens"],
            "gen_ai.usage.output_tokens": reply["output_tokens"],
        }
        spans.append(chat_span(turn, parent=None, changes=changes))
    spans.append(tool_span(1, parent=None))
    tokens = (truth["input_tokens"], truth["output_tokens"])
    metrics = genai_metrics(calls=2, tools=1, tokens=tokens)
    result = run("tool.call", b.traces_from(*spans), metrics_of(metrics), journal(2))
    assert not {c for c in checks(result) if c.startswith(("tool.", "agent."))}
    assert passing(result) == set(checks(result))


# --- tool checks --------------------------------------------------------------------------


def test_tool_spans_are_matched_by_call_id() -> None:
    swapped = [*agent_run()]
    swapped[2] = tool_span(2, start=1500 * MS, end=1550 * MS)
    swapped[4] = tool_span(1, start=2500 * MS, end=2550 * MS)
    result = agent(swapped)
    for check_id in ("tool.name", "tool.call_id", "tool.span_name"):
        assert outcome(result, check_id)[0] == "pass", check_id


def test_tool_spans_without_ids_are_matched_in_start_order() -> None:
    spans = [*agent_run()]
    spans[2] = tool_span(1, changes={"gen_ai.tool.call.id": None})
    spans[4] = tool_span(2, changes={"gen_ai.tool.call.id": None})
    result = agent(spans)
    assert outcome(result, "tool.name") == ("pass", "pass")
    assert outcome(result, "tool.call_id") == ("missing", "missing")


def test_a_tool_call_id_the_model_did_not_send_fails() -> None:
    spans = replaced(agent_run(), 4, tool_span(2, changes={"gen_ai.tool.call.id": "run-7"}))
    result = agent(spans)
    assert outcome(result, "tool.call_id") == ("fail", "fail")
    assert observed(result, "tool.call_id").startswith("tool call 2: gen_ai.tool.call.id=")
    assert outcome(result, "tool.name") == ("pass", "pass")  # still matched, in order


@pytest.mark.parametrize(
    ("position", "span", "check_id", "expected"),
    [
        (2, tool_span(1, changes={"gen_ai.tool.type": "extension"}), "tool.type", ("fail", "fail")),
        (
            2,
            tool_span(1, changes={"gen_ai.operation.name": "tool"}),
            "tool.operation",
            ("fail", "fail"),
        ),
        (2, tool_span(1, kind=b.CLIENT), "tool.span_kind", ("fail", "fail")),
        (2, tool_span(1, changes={"gen_ai.tool.name": "weather"}), "tool.name", ("fail", "fail")),
    ],
)
def test_tool_checks_fail(
    position: int, span: Doc, check_id: str, expected: tuple[str, str]
) -> None:
    result = agent(replaced(agent_run(), position, span))
    assert outcome(result, check_id) == expected
    assert observed(result, check_id).startswith("tool call 1: ")


def test_tool_span_name_fails_on_another_name() -> None:
    span = tool_span(1)
    span["name"] = "get_weather"
    result = agent(replaced(agent_run(), 2, span))
    assert outcome(result, "tool.span_name") == ("fail", "fail")


def test_no_tool_spans_are_missing_not_not_applicable() -> None:
    """L0 of a framework usually emits nothing for tools; that is the finding (ADR-0033)."""
    spans = [s for s in agent_run() if not s["spanId"].startswith("d")]
    tool_metrics = {k: v for k, v in genai_metrics().items() if k != "tool"}
    result = agent(spans, tool_metrics)
    for check_id in (
        "tool.count",
        "tool.name",
        "tool.call_id",
        "tool.span_kind",
        "metric.tool_duration",
    ):
        assert outcome(result, check_id)[0] == "missing", check_id


def test_tool_count_counts_tool_spans() -> None:
    result = agent([*agent_run(), tool_span(1, span_id="d000000000000009")])
    assert outcome(result, "tool.count") == ("fail", None)
    assert observed(result, "tool.count") == "3 tool spans for 2 tool calls"


def test_tool_spans_without_name_or_call_id_are_findings() -> None:
    """Expected finding: execute_tool spans that carry neither gen_ai.tool.name nor
    gen_ai.tool.call.id are still tool spans; both checks report them missing."""
    bare = {"gen_ai.tool.name": None, "gen_ai.tool.call.id": None}
    spans = replaced(
        replaced(agent_run(), 2, tool_span(1, changes=bare)), 4, tool_span(2, changes=bare)
    )
    result = agent(spans)
    assert outcome(result, "tool.count") == ("pass", None)
    assert outcome(result, "tool.name") == ("missing", "missing")
    assert outcome(result, "tool.call_id") == ("missing", "missing")
    assert outcome(result, "tool.operation") == ("pass", "pass")
    assert outcome(result, "agent.tree") == ("pass", None)


def test_declared_not_applicable_is_not_scored() -> None:
    """The ADR-0009 rule still holds for checks whose values an API never reports, such as a
    tool call id an API does not send (ADR-0033, section 2)."""
    declared = frozenset({"tool.call_id"})
    result = agent(not_applicable=declared)
    for check_id in declared:
        assert outcome(result, check_id) == ("not_applicable", "not_applicable")


# --- agent checks -------------------------------------------------------------------------


def test_a_tool_runner_without_an_agent_name_is_scored_not_excused() -> None:
    """SDK tool runners emit invoke_agent without a name: agent checks apply wherever a subject
    runs agent.loop, so the missing name is a finding. Only a skipped scenario is unscored."""
    unnamed = agent_span(changes={"gen_ai.agent.name": None}, name="invoke_agent")
    result = agent(replaced(agent_run(), 0, unnamed))
    assert outcome(result, "agent.name") == ("missing", "missing")
    assert outcome(result, "agent.span_name") == ("fail", "fail")
    assert (
        observed(result, "agent.span_name")
        == '"invoke_agent", expected "invoke_agent weather_agent"'
    )
    for check_id in ("agent.count", "agent.operation", "agent.span_kind", "agent.tree"):
        assert outcome(result, check_id)[0] == "pass", check_id


def test_an_agent_span_named_after_the_model_fails_its_name_checks() -> None:
    """Expected finding: an agent span named after the model by default (invoke_agent mock-chat)."""
    by_model = agent_span(changes={"gen_ai.agent.name": None}, name=f"invoke_agent {MODEL}")
    result = agent(replaced(agent_run(), 0, by_model))
    assert outcome(result, "agent.span_name") == ("fail", "fail")
    assert observed(result, "agent.span_name") == (
        '"invoke_agent mock-chat", expected "invoke_agent weather_agent"'
    )
    assert outcome(result, "agent.name") == ("missing", "missing")
    named_too = agent_span(changes={"gen_ai.agent.name": MODEL}, name=f"invoke_agent {MODEL}")
    assert outcome(agent(replaced(agent_run(), 0, named_too)), "agent.name") == ("fail", "fail")


def test_a_workflow_subject_expects_invoke_workflow() -> None:
    workflow = agent_span(
        changes={"gen_ai.operation.name": "invoke_workflow"}, name=f"invoke_workflow {AGENT}"
    )
    spans = replaced(agent_run(), 0, workflow)
    as_workflow = agent(spans, agent_entrypoint="workflow")
    for check_id in ("agent.operation", "agent.span_name", "agent.tree", "agent.count"):
        assert outcome(as_workflow, check_id)[0] == "pass", check_id
    as_agent = agent(spans)
    assert outcome(as_agent, "agent.operation") == ("fail", "fail")
    assert outcome(as_agent, "agent.tree") == ("pass", None)  # either root


def test_agent_name_under_1_41_0_workflow_is_an_alias() -> None:
    """1.41.0's invoke_workflow span names the workflow in gen_ai.workflow.name."""
    span = agent_span(changes={"gen_ai.agent.name": None, "gen_ai.workflow.name": AGENT})
    result = agent(replaced(agent_run(), 0, span))
    assert outcome(result, "agent.name") == ("pass", "missing")
    assert observed(result, "agent.name") == "gen_ai.workflow.name string (alias)"


def test_agent_tokens_are_totals_over_the_turns() -> None:
    span = agent_span(changes={"gen_ai.usage.input_tokens": 150})  # the last call's only
    result = agent(replaced(agent_run(), 0, span))
    assert outcome(result, "agent.input_tokens") == ("fail", "fail")
    assert outcome(result, "agent.output_tokens") == ("pass", "pass")
    # The chat spans carry tokens too; that is not the agent span's value.
    no_tokens = agent_span(changes={"gen_ai.usage.input_tokens": None})
    assert outcome(agent(replaced(agent_run(), 0, no_tokens)), "agent.input_tokens")[0] == "missing"


def test_agent_shape_checks_fail() -> None:
    wrong = agent_span(kind=b.CLIENT, name="invoke_agent")
    result = agent(replaced(agent_run(), 0, wrong))
    assert outcome(result, "agent.span_kind") == ("fail", "fail")
    assert outcome(result, "agent.span_name") == ("fail", "fail")


def test_agent_count_counts_root_agent_spans() -> None:
    nested = agent_span(span_id="a000000000000002", parent=ROOT, start=10 * MS, end=3990 * MS)
    assert outcome(agent([*agent_run(), nested]), "agent.count") == ("pass", None)
    second = agent_span(span_id="a000000000000003", trace_id="1" * 32)
    result = agent([*agent_run(), second])
    assert outcome(result, "agent.count") == ("fail", None)
    assert observed(result, "agent.count") == "2 root agent spans, expected 1"


def test_no_agent_span_is_missing() -> None:
    spans = [{**s, "parentSpanId": ""} for s in agent_run() if s["spanId"] != ROOT]
    result = agent(spans)
    for check_id in ("agent.count", "agent.name", "agent.tree", "agent.span_kind"):
        assert outcome(result, check_id)[0] == "missing", check_id


def test_agent_tree_needs_every_call_and_tool_under_the_root() -> None:
    elsewhere = chat_span(2, trace_id="2" * 32, parent=None)
    result = agent(replaced(agent_run(), 3, elsewhere))
    assert outcome(result, "agent.tree") == ("fail", None)
    assert "in another trace" in observed(result, "agent.tree")
    orphan = tool_span(1, parent="9" * 16)
    result = agent(replaced(agent_run(), 2, orphan))
    assert (
        observed(result, "agent.tree")
        == 'tool span "execute_tool get_weather" not under "invoke_agent weather_agent"'
    )
    # A tool span under a chat span is under the root too: the conventions leave its parent open.
    under_chat = tool_span(1, parent="c000000000000001")
    assert outcome(agent(replaced(agent_run(), 2, under_chat)), "agent.tree") == ("pass", None)
    calls_gone = [s for s in agent_run() if not s["spanId"].startswith(("c", "e"))]
    assert outcome(agent(calls_gone), "agent.tree") == ("fail", None)


# --- metric readings ----------------------------------------------------------------------


def test_metric_capability_passes_on_values_conformance_on_form() -> None:
    metrics = genai_metrics()
    metrics["input"] = b.histogram(
        "gen_ai.client.inference.usage.input_tokens",
        "{token}",
        [(COMMON | {"gen_ai.token.modality": "text"}, 3, 350.0)],
    )
    result = agent(metrics=metrics)
    assert outcome(result, "metric.token_usage") == ("pass", "fail")
    assert observed(result, "metric.token_usage", "conformance") == (
        "gen_ai.client.inference.usage.input_tokens is histogram, expected sum"
    )


def test_metric_reading_with_a_part_missing_fails() -> None:
    metrics = {k: v for k, v in genai_metrics().items() if k != "output"}
    result = agent(metrics=metrics)
    assert outcome(result, "metric.token_usage") == ("fail", "fail")
    assert (
        observed(result, "metric.token_usage")
        == "gen_ai.client.inference.usage.output_tokens: none"
    )


def test_metric_values_that_differ_fail_under_either_version() -> None:
    assert outcome(agent(metrics=genai_metrics(calls=2)), "metric.operation_duration") == (
        "fail",
        "fail",
    )
    assert outcome(agent(metrics=v141_metrics(calls=2)), "metric.operation_duration") == (
        "fail",
        "fail",
    )
    assert outcome(agent(metrics=v141_metrics(tools=1)), "metric.tool_duration") == ("fail", "fail")


def test_tool_and_agent_data_points_never_count_as_model_calls() -> None:
    """1.41.0 records tools in the same histogram; v0.1.0's inference histogram filters by
    operation too, so a tool point in it does not make a fourth call."""
    tool = {"gen_ai.operation.name": "execute_tool", "gen_ai.provider.name": "openai"}
    metrics = genai_metrics()
    metrics["duration"] = b.histogram(
        "gen_ai.client.inference.duration", "s", [(COMMON, 3, 1.2), (tool, 2, 0.1)]
    )
    assert outcome(agent(metrics=metrics), "metric.operation_duration") == ("pass", "pass")


def test_required_attributes_differ_between_versions() -> None:
    metrics = genai_metrics()
    metrics["tool"] = b.histogram("gen_ai.execute_tool.duration", "s", [({}, 2, 0.1)])
    result = agent(metrics=metrics)
    assert outcome(result, "metric.tool_duration") == ("pass", "fail")
    assert observed(result, "metric.tool_duration", "conformance") == (
        "gen_ai.execute_tool.duration points lack gen_ai.tool.name"
    )


def test_no_metrics_are_missing_and_unreadable_metrics_are_errors() -> None:
    traces = b.traces_from(*agent_run())
    result = run("agent.loop", traces, b"", journal())
    assert outcome(result, "metric.operation_duration") == ("missing", "missing")
    assert outcome(result, "dup.metric") == ("missing", None)
    broken = run("agent.loop", traces, b"not json", journal())
    assert outcome(broken, "metric.token_usage") == ("error", "error")


# --- duplicates (ADR-0031) ----------------------------------------------------------------


def test_http_spans_to_the_mock_at_most_one_per_request() -> None:
    assert observed(agent(), "dup.http_span") == "3 HTTP spans for 3 requests"
    twice = agent(
        [*agent_run(), *(http_span(t) | {"spanId": f"e10000000000000{t}"} for t in (1, 2, 3))]
    )
    assert outcome(twice, "dup.http_span") == ("fail", None)
    assert observed(twice, "dup.http_span") == "6 HTTP spans for 3 requests"
    elsewhere = agent([*agent_run(), http_span(1, "collector") | {"spanId": "e200000000000001"}])
    assert outcome(elsewhere, "dup.http_span") == ("pass", None)
    none = [s for s in agent_run() if not s["spanId"].startswith("e")]
    assert outcome(agent(none), "dup.http_span") == ("pass", None)  # none is not a duplicate


def test_http_span_count_needs_the_journal() -> None:
    traces = b.traces_from(*agent_run())
    result = run("agent.loop", traces, metrics_of(genai_metrics()), None)
    assert outcome(result, "dup.http_span") == ("error", None)
    assert outcome(result, "dup.propagation") == ("error", None)


def test_propagation_headers_per_request() -> None:
    assert outcome(agent(), "dup.propagation") == ("pass", None)
    assert outcome(agent(log=journal(traceparent=0)), "dup.propagation") == ("pass", None)
    doubled = agent(log=journal(traceparent=2))
    assert outcome(doubled, "dup.propagation") == ("fail", None)
    assert observed(doubled, "dup.propagation") == "request 1 carries 2 traceparent headers"


def test_a_setup_that_records_nothing_passes_no_duplicate_check() -> None:
    """An uninstrumented run: no spans, no metrics, no traceparent. Before the ADR-0031
    amendment it passed dup.http_span and dup.propagation and scored above zero."""
    for scenario in ("chat.basic", "agent.loop"):
        result = run(scenario, b.traces_from(), metrics_of({}), journal(traceparent=0))
        assert not passing(result), scenario
        assert observed(result, "dup.http_span") == "nothing to inspect"
        dup = {c: outcome(result, c)[0] for c in checks(result) if c.startswith("dup.")}
        assert dup == {
            "dup.call_span": "missing",
            "dup.export": "missing",
            "dup.http_span": "not_applicable",
            "dup.metric": "missing",
            "dup.propagation": "not_applicable",
        }, scenario


def test_spans_without_http_or_headers_are_scored_as_before() -> None:
    """Only a run with no span at all has nothing to inspect: a setup that records GenAI spans
    but no HTTP span or header is scored on the same checks as one that does."""
    none = [s for s in agent_run() if not s["spanId"].startswith("e")]
    result = agent(none, log=journal(traceparent=0))
    assert outcome(result, "dup.http_span") == ("pass", None)
    assert outcome(result, "dup.propagation") == ("pass", None)


def test_a_journal_without_header_counts_is_an_error() -> None:
    """Evidence from before the mock counted headers must be measured again (ADR-0031)."""
    result = agent(log=journal(traceparent=None))
    assert outcome(result, "dup.propagation") == ("error", None)
    assert outcome(agent(log=b""), "dup.propagation") == ("missing", None)
    assert outcome(agent(log=b"[1]\n"), "dup.propagation") == ("error", None)


def test_spans_exported_twice() -> None:
    assert outcome(agent(), "dup.export") == ("pass", None)
    result = agent([*agent_run(), tool_span(1)])
    assert outcome(result, "dup.export") == ("fail", None)
    assert observed(result, "dup.export") == "1 span exported up to 2 times"
    assert outcome(
        run("agent.loop", b"", metrics_of(genai_metrics()), journal()), "dup.export"
    ) == (
        "missing",
        None,
    )


def test_metrics_recorded_twice() -> None:
    assert outcome(agent(), "dup.metric") == ("pass", None)
    assert outcome(agent(metrics=v141_metrics()), "dup.metric") == ("pass", None)
    doubled = agent(metrics=genai_metrics(calls=6))
    assert outcome(doubled, "dup.metric") == ("fail", None)
    assert (
        observed(doubled, "dup.metric")
        == "gen_ai.client.inference.duration: 6 data points for 3 calls"
    )
    tokens = agent(metrics=genai_metrics(tokens=(700, 92)))
    assert outcome(tokens, "dup.metric") == ("fail", None)
    assert (
        observed(tokens, "dup.metric")
        == "gen_ai.client.inference.usage.input_tokens: 700, 2 times the input_tokens"
    )


def test_two_pipelines_recording_one_stream_are_two_streams() -> None:
    once = list(v141_metrics().values())
    traces = b.traces_from(*agent_run())
    two = b.metrics_from_scopes(("sdk", once), ("instrumentation", once))
    result = run("agent.loop", traces, two, journal())
    assert outcome(result, "dup.metric") == ("fail", None)


def test_dup_metric_on_a_failed_call_without_tokens() -> None:
    traces = b.traces_from(conformant_span("error"))
    metrics = conformant_metrics(0, 0)
    result = run("chat.error", traces, metrics, journal(1))
    assert outcome(result, "dup.metric") == ("pass", None)


# --- identity (issue #29) -----------------------------------------------------------------


def test_service_name_is_the_configured_one() -> None:
    assert observed(agent(), "resource.service_name") == 'service.name "canitrace-driver"'
    executable = b.traces_from(*agent_run(), service="python3.14")
    result = run("agent.loop", executable, metrics_of(genai_metrics()), journal())
    assert outcome(result, "resource.service_name") == ("fail", None)
    assert observed(result, "resource.service_name") == (
        'service.name "python3.14", expected "canitrace-driver"'
    )
    own = run(
        "agent.loop",
        executable,
        metrics_of(genai_metrics()),
        journal(),
        config={"OTEL_SERVICE_NAME": "python3.14"},
    )
    assert outcome(own, "resource.service_name") == ("pass", None)
    unnamed = b.traces_from(*agent_run(), service=None)
    result = run("agent.loop", unnamed, metrics_of(genai_metrics()), journal())
    assert (
        observed(result, "resource.service_name")
        == 'service.name none, expected "canitrace-driver"'
    )


def test_scope_name_on_the_call_spans() -> None:
    assert outcome(agent(), "scope.name") == ("pass", None)
    resource = {"otel.scope.name": "obi"}
    traces = b.traces_from(*agent_run(), scope="", resource=resource)
    result = run("agent.loop", traces, metrics_of(genai_metrics()), journal())
    assert outcome(result, "scope.name") == ("fail", None)
    assert (
        observed(result, "scope.name")
        == 'no scope name on "chat mock-chat"; otel.scope.name on the resource'
    )


def test_identity_without_call_spans_is_missing() -> None:
    traces = b.traces_from(agent_span())
    result = run("agent.loop", traces, metrics_of(genai_metrics()), journal())
    assert outcome(result, "resource.service_name") == ("missing", None)
    assert outcome(result, "scope.name") == ("missing", None)


# --- the chat scenarios under rubric 2 ----------------------------------------------------


@pytest.mark.parametrize("scenario", ["basic", "cached", "error"])
def test_chat_scenarios_score_like_rubric_1(scenario: str) -> None:
    tokens = {"basic": (23, 7), "cached": (1310, 9), "error": (0, 0)}[scenario]
    traces = b.traces_from(conformant_span(scenario))
    metrics = conformant_metrics(*tokens)
    v1 = run(f"chat.{scenario}", traces, metrics, journal(1), rubric=load_rubric("1"))
    v2 = run(f"chat.{scenario}", traces, metrics, journal(1))
    shared = set(checks(v1)) & set(checks(v2))
    assert shared == set(checks(v1)) - {"span.single"}
    for check_id in shared:
        assert outcome(v1, check_id) == outcome(v2, check_id), check_id
    assert outcome(v2, "dup.call_span") == outcome(v1, "span.single")


def test_v2_metric_notes_name_the_version_of_a_chat_call() -> None:
    traces = b.traces_from(conformant_span("basic"))
    result = run("chat.basic", traces, conformant_metrics(23, 7), journal(1))
    assert observed(result, "metric.token_usage", "conformance") == (
        "gen_ai.client.token.usage histogram (1.41.0)"
    )


def test_bedrock_without_response_ids_must_declare_them() -> None:
    """Bedrock's turns have no response id (ADR-0022): the subject declares the check."""
    api = "aws.bedrock.converse"
    with pytest.raises(ScoringError, match=r"call\.response_id"):
        agent(api=api)
    declared = frozenset({"call.response_id", "call.response_model"})
    result = agent(api=api, not_applicable=declared)
    for check_id in declared:
        assert outcome(result, check_id) == ("not_applicable", "not_applicable")
    # Tool spans are matched by Bedrock's own ids; ours carry OpenAI's, so they fall back to order.
    assert outcome(result, "tool.name") == ("pass", "pass")
    assert observed(result, "tool.call_id").startswith("tool call 1: ")


# --- the rubric a result was scored with --------------------------------------------------


def test_results_keep_their_rubric_and_are_rescored_with_it() -> None:
    traces = b.traces_from(conformant_span("basic"))
    metrics = conformant_metrics(23, 7)
    first = run("chat.basic", traces, metrics, journal(1), rubric=load_rubric("1"))
    assert rubric_of(first) == load_rubric("1")
    again = run("chat.basic", traces, metrics, journal(1), rubric=rubric_of(first))
    assert again == first
    second = run("chat.basic", traces, metrics, journal(1))
    assert rubric_of(second) == RUBRIC


def test_a_rubric_without_a_scorer_is_refused() -> None:
    unknown = {**RUBRIC, "version": "9"}
    with pytest.raises(ScoringError, match="no scorer for rubric version 9"):
        agent(rubric=unknown)


def test_spans_are_classified_by_marker() -> None:
    spans = read_spans(b.traces_from(*agent_run()))
    truth = derived_truth(load_scenario("agent.loop", 1)["truth"], "agent")
    kinds = classify(spans, RUBRIC, truth)
    assert [len(kinds.calls), len(kinds.tools), len(kinds.agents), len(kinds.others)] == [
        3,
        2,
        1,
        3,
    ]
    assert [s.name for s in kinds.roots()] == [f"invoke_agent {AGENT}"]
