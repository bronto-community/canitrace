"""Score the evidence of one subject, layer and scenario against a rubric (ADR-0010).

`score` is a pure function: the same repeats, rubric and scorer identity give a byte-identical
result. It reads no clock, no environment and no files other than the packaged scenario.

The rubric's own version picks how its checks are evaluated: rubric 1 here, rubric 2 in
``canitrace.scoring_v2`` (ADR-0033). A result records the rubric it was scored with, and
``canitrace.rubric.rubric_of`` loads that rubric again to re-score it.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from canitrace.documents import DocumentError, digest, validate
from canitrace.otlp import OtlpError, Point, Span, Value, read_points, read_spans
from canitrace.rubric import (
    available_truth,
    checks_for,
    load_scenario,
    manifest_api,
    truth_keys,
    unreported_keys,
)

Doc = dict[str, Any]
Truth = Mapping[str, Any]

_OPERATION = "gen_ai.operation.name"
_PER_RUN_FIELDS = ("run_id", "created_at", "repeat")


class ScoringError(ValueError):
    """The inputs do not belong together, so no result can be written."""


@dataclass(frozen=True)
class Unreadable:
    """A signal whose evidence could not be read. Checks on it score `error`."""

    reason: str


NOT_CAPTURED = Unreadable("not captured")


@dataclass(frozen=True)
class Repeat:
    """One run's evidence. ``journal`` is the mock journal, one entry per request; only rubric
    v2's duplicate checks read it (ADR-0031)."""

    manifest: Doc
    index: Doc
    spans: tuple[Span, ...] | Unreadable
    points: tuple[Point, ...] | Unreadable
    journal: tuple[Doc, ...] | Unreadable = NOT_CAPTURED

    @classmethod
    def from_otlp(
        cls,
        manifest: Doc,
        index: Doc,
        traces: bytes | None,
        metrics: bytes | None,
        journal: bytes | None = None,
    ) -> "Repeat":
        """Build a repeat from raw OTLP/JSON exports and the mock journal; None means the
        signal was not captured."""
        return cls(
            manifest,
            index,
            _read(read_spans, traces),
            _read(read_points, metrics),
            _read_journal(journal),
        )


def _read[T](reader: Callable[[bytes], T], data: bytes | None) -> T | Unreadable:
    if data is None:
        return NOT_CAPTURED
    try:
        return reader(data)
    except OtlpError as error:
        return Unreadable(f"unreadable OTLP: {error}")


def _read_journal(data: bytes | None) -> tuple[Doc, ...] | Unreadable:
    """The mock journal's entries: JSON lines, one object per request (ADR-0013)."""
    if data is None:
        return NOT_CAPTURED
    entries: list[Doc] = []
    try:
        for number, line in enumerate(data.decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            entry: object = json.loads(line)
            if not isinstance(entry, dict):
                return Unreadable(f"unreadable journal: line {number} is not an object")
            entries.append(cast(Doc, entry))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        return Unreadable(f"unreadable journal: {error}")
    return tuple(entries)


@dataclass(frozen=True)
class Verdict:
    outcome: str
    observed: str | None = None


MISSING = Verdict("missing")

# --- value helpers ------------------------------------------------------------------------


def type_label(value: Value) -> str:
    match value:
        case bool():
            return "bool"
        case int():
            return "int"
        case float():
            return "double"
        case str():
            return "string"
        case tuple():
            items = cast(tuple[Value, ...], value)
            return "string[]" if all(isinstance(v, str) for v in items) else "array"
        case None:
            return "empty"
        case _:
            return "map"


def short(value: object) -> str:
    if isinstance(value, tuple):
        value = list(cast(tuple[object, ...], value))
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 60 else text[:57] + "..."


def note(text: str) -> str:
    return text if len(text) <= 200 else text[:197] + "..."


def _non_empty(value: Value) -> bool:
    return value not in (None, "", ())


def _strict_equal(value: Value, expected: object, value_type: str) -> bool:
    if type_label(value) != value_type:
        return False
    if value_type == "string[]":
        return value == tuple(cast(list[str], expected))
    return value == expected


def lenient_equal(value: Value, expected: object) -> bool:
    """Same information, whatever the encoding: "23" or 23.0 for 23, "stop" for ["stop"]."""
    if isinstance(expected, list):
        wanted = cast(list[object], expected)
        if isinstance(value, tuple):
            return list(cast(tuple[object, ...], value)) == wanted
        if isinstance(value, str):
            if len(wanted) == 1 and value == wanted[0]:
                return True
            try:
                return json.loads(value) == wanted
            except json.JSONDecodeError:
                return False
        return False
    if isinstance(expected, int) and not isinstance(expected, bool):
        if isinstance(value, bool):
            return False
        if isinstance(value, int | float):
            return value == expected
        return isinstance(value, str) and value.strip().isdigit() and int(value) == expected
    if isinstance(value, tuple):
        items = cast(tuple[object, ...], value)
        return len(items) == 1 and items[0] == expected
    return value == expected


# --- span checks --------------------------------------------------------------------------


def true_values(truth: Truth, key: str) -> list[object]:
    """The true value of a truth key, then the scenario's equivalents of it (ADR-0018)."""
    equivalents = cast(Mapping[str, list[object]], truth.get("equivalents", {}))
    return [truth[key], *equivalents.get(key, [])]


def call_spans(spans: Sequence[Span], rubric: Doc, truth: Truth) -> list[Span]:
    markers = rubric["call_span"]["markers"]
    return [
        span
        for span in spans
        if any(m in span.attributes for m in markers)
        and span.attributes.get(_OPERATION, truth["operation"]) == truth["operation"]
    ]


def _off_call_spans(
    spans: Sequence[Span], calls: Sequence[Span], names: Sequence[str]
) -> Verdict | None:
    """A fail naming the first non-call span that carries one of the names, if any does."""
    for span in spans:
        if any(span is call for call in calls):
            continue
        for name in names:
            if name in span.attributes:
                where = f"non-call span {short(span.name)}"
                return Verdict("fail", note(f"{name} present only on {where}"))
    return None


def span_attribute(
    spans: Sequence[Span], calls: Sequence[Span], probe: Doc, truth: Truth
) -> tuple[Verdict, Verdict]:
    """Score an attribute on the call spans; one found only on another span fails both axes."""
    attribute: str = probe["attribute"]
    value_type: str = probe["value_type"]
    present = "present" in probe["expect"]
    expected = None if present else truth[probe["expect"]["truth"]]
    accepted = [] if present else true_values(truth, probe["expect"]["truth"])
    aliases = [a["name"] for a in probe["aliases"]]

    def lenient(value: Value) -> bool:
        return _non_empty(value) if present else any(lenient_equal(value, e) for e in accepted)

    def strict(value: Value) -> bool:
        if present:
            return type_label(value) == value_type and _non_empty(value)
        return any(_strict_equal(value, e, value_type) for e in accepted)

    wanted = "a value" if present else short(expected)

    names = (attribute, *aliases)
    found = [(n, s.attributes[n]) for s in calls for n in names if n in s.attributes]
    if not found:
        capability = _off_call_spans(spans, calls, names) or MISSING
    else:
        hit = next(((n, v) for n, v in found if lenient(v)), None)
        if hit:
            alias = " (alias)" if hit[0] != attribute else ""
            capability = Verdict("pass", note(f"{hit[0]} {type_label(hit[1])}{alias}"))
        else:
            name, value = found[0]
            capability = Verdict("fail", note(f"{name}={short(value)}, expected {wanted}"))

    problems: list[str] = []
    for span in calls:
        if attribute not in span.attributes:
            continue
        value = span.attributes[attribute]
        if _OPERATION not in span.attributes:
            problems.append(f"{attribute} on a span without {_OPERATION}")
        elif type_label(value) != value_type:
            problems.append(f"{attribute} is {type_label(value)}, expected {value_type}")
        elif not strict(value):
            problems.append(f"{attribute}={short(value)}, expected {wanted}")
        else:
            return capability, Verdict("pass", note(f"{attribute} {value_type}"))
    if problems:
        return capability, Verdict("fail", note(problems[0]))
    return capability, _off_call_spans(spans, calls, (attribute,)) or MISSING


def span_shape(spans: Sequence[Span], probe: Doc, truth: Truth) -> Verdict:
    kind: str = probe["type"]
    expected: str = probe["expect"]
    if kind == "span_name":
        expected = expected.format_map({k: truth[k] for k in truth})
    if not spans:
        return MISSING

    def actual(span: Span) -> str:
        return {"span_kind": span.kind, "span_name": span.name, "span_status": span.status}[kind]

    if any(actual(s) == expected for s in spans):
        return Verdict("pass", note(short(expected)))
    return Verdict("fail", note(f"{short(actual(spans[0]))}, expected {short(expected)}"))


def span_count(spans: Sequence[Span], truth: Truth) -> Verdict:
    calls: int = truth["calls"]
    if not spans:
        return MISSING
    noun = "span" if len(spans) == 1 else "spans"
    outcome = "pass" if len(spans) == calls else "fail"
    return Verdict(outcome, f"{len(spans)} {noun} for {calls} {'call' if calls == 1 else 'calls'}")


# --- metric checks ------------------------------------------------------------------------


def merge_streams(points: Sequence[Point]) -> list[Point]:
    """One point per metric stream: the latest for cumulative streams, the total for delta."""
    merged: dict[tuple[str, str], Point] = {}
    for point in points:
        key = (point.metric, json.dumps(sorted(point.attributes.items()), default=str))
        previous = merged.get(key)
        if previous is None:
            merged[key] = point
        elif point.temporality == "cumulative" or point.instrument == "gauge":
            if point.time >= previous.time:
                merged[key] = point
        else:
            merged[key] = Point(
                metric=point.metric,
                instrument=point.instrument,
                unit=point.unit,
                temporality=point.temporality,
                time=max(point.time, previous.time),
                attributes=point.attributes,
                count=None if point.count is None else point.count + (previous.count or 0),
                sum=None if point.sum is None else point.sum + (previous.sum or 0),
                value=None if point.value is None else point.value + (previous.value or 0),
            )
    return list(merged.values())


def measure(streams: Sequence[Point], expect: Doc, truth: Truth) -> str | None:
    """None when the streams carry the true values, else a note on the first difference."""
    if "count" in expect:
        total = sum(p.count or 0 for p in streams)
        calls = truth[expect["count"]]
        return None if total == calls else f"count {total}, expected {calls}"
    sum_by = expect["sum_by"]
    for value, key in sorted(sum_by["values"].items()):
        selected = [p for p in streams if p.attributes.get(sum_by["attribute"]) == value]
        total = sum((p.sum if p.sum is not None else p.value) or 0 for p in selected)
        if not selected or total != truth[key]:
            whole = isinstance(total, float) and total.is_integer()
            shown = "none" if not selected else short(int(total) if whole else total)
            return f"{sum_by['attribute']}={value} sum {shown}, expected {truth[key]}"
    return None


def _metric(points: Sequence[Point], probe: Doc, truth: Truth) -> tuple[Verdict, Verdict]:
    name: str = probe["metric"]
    streams = merge_streams(points)
    first_failure: str | None = None
    capability = MISSING
    for candidate in (name, *(a["name"] for a in probe["aliases"])):
        selected = [p for p in streams if p.metric == candidate]
        if not selected:
            continue
        difference = measure(selected, probe["expect"], truth)
        if difference is None:
            alias = " (alias)" if candidate != name else ""
            capability = Verdict("pass", note(f"{candidate} {selected[0].instrument}{alias}"))
            break
        first_failure = first_failure or f"{candidate}: {difference}"
    else:
        if first_failure:
            capability = Verdict("fail", note(first_failure))

    selected = [p for p in streams if p.metric == name]
    if not selected:
        return capability, MISSING
    problems: list[str] = []
    instruments = sorted({p.instrument for p in selected})
    if instruments != [probe["instrument"]]:
        problems.append(f"{name} is {'/'.join(instruments)}, expected {probe['instrument']}")
    units = sorted({p.unit for p in selected})
    if units != [probe["unit"]]:
        problems.append(f"{name} unit {short('/'.join(units))}, expected {short(probe['unit'])}")
    absent = sorted(set(probe["required_attributes"]) - common_attributes(selected))
    if absent:
        problems.append(f"{name} points lack {', '.join(absent)}")
    difference = measure(selected, probe["expect"], truth)
    if difference:
        problems.append(f"{name}: {difference}")
    if problems:
        return capability, Verdict("fail", note(problems[0]))
    return capability, Verdict("pass", note(f"{name} {probe['instrument']}"))


def common_attributes(points: Sequence[Point]) -> set[str]:
    common: set[str] | None = None
    for point in points:
        common = set(point.attributes) if common is None else common & set(point.attributes)
    return common or set()


# --- assembling the result ----------------------------------------------------------------


def _evaluate(check: Doc, repeat: Repeat, rubric: Doc, truth: Truth) -> tuple[Verdict, Verdict]:
    probe = check["probe"]
    if probe["type"] == "metric":
        if isinstance(repeat.points, Unreadable):
            failed = Verdict("error", note(f"metrics {repeat.points.reason}"))
            return failed, failed
        return _metric(repeat.points, probe, truth)
    if isinstance(repeat.spans, Unreadable):
        failed = Verdict("error", note(f"traces {repeat.spans.reason}"))
        return failed, failed
    calls = call_spans(repeat.spans, rubric, truth)
    if probe["type"] == "span_attribute":
        return span_attribute(repeat.spans, calls, probe, truth)
    verdict = span_count(calls, truth) if probe["type"] == "span_count" else None
    verdict = verdict or span_shape(calls, probe, truth)
    return verdict, verdict


type Evaluate = Callable[[Doc, Repeat], tuple[Verdict, Verdict]]


def _engine(rubric: Doc, truth: Truth, agent_entrypoint: str) -> Evaluate:
    """How the rubric's checks are evaluated, picked by the rubric's version."""
    if rubric["version"] == "1":
        return lambda check, repeat: _evaluate(check, repeat, rubric, truth)
    if rubric["version"] == "2":
        # Imported here: rubric v2's checks build on this module's helpers.
        from canitrace import scoring_v2

        return scoring_v2.evaluator(rubric, truth, agent_entrypoint)
    raise ScoringError(f"no scorer for rubric version {rubric['version']}")


def _combine(verdicts: Sequence[Verdict]) -> Doc:
    outcomes = [v.outcome for v in verdicts]
    if len(set(outcomes)) > 1:
        return {"outcome": "flaky", "per_repeat": outcomes}
    axis: Doc = {"outcome": outcomes[0]}
    notes = {v.observed for v in verdicts}
    if len(notes) == 1 and verdicts[0].observed:
        axis["observed"] = verdicts[0].observed
    return axis


def _check_inputs(repeats: Sequence[Repeat]) -> None:
    if not repeats:
        raise ScoringError("no repeats")
    problems: list[str] = []
    first = {k: v for k, v in repeats[0].manifest.items() if k not in _PER_RUN_FIELDS}
    for position, repeat in enumerate(repeats):
        try:
            validate(repeat.manifest)
            validate(repeat.index)
        except DocumentError as error:
            problems.append(f"repeat {position}: {error}")
            continue
        if repeat.manifest["schema"] != "canitrace.run-manifest/1":
            problems.append(f"repeat {position}: manifest is not a run manifest")
        elif repeat.index["schema"] != "canitrace.evidence-index/1":
            problems.append(f"repeat {position}: index is not an evidence index")
        elif repeat.index["manifest_sha256"] != digest(repeat.manifest):
            problems.append(f"repeat {position}: evidence index names another manifest")
        elif repeat.manifest["repeat"] != {"index": position, "of": len(repeats)}:
            problems.append(f"repeat {position}: manifest says {repeat.manifest['repeat']}")
        elif {k: v for k, v in repeat.manifest.items() if k not in _PER_RUN_FIELDS} != first:
            problems.append(f"repeat {position}: manifest differs from repeat 0 beyond the run")
    if problems:
        raise ScoringError("; ".join(problems))


def score(
    repeats: Sequence[Repeat],
    *,
    rubric: Doc,
    scorer_version: str,
    scorer_commit: str,
    not_applicable: frozenset[str] = frozenset(),
    agent_entrypoint: str = "agent",
) -> Doc:
    """Score every repeat of one subject, layer and scenario; returns a validated result.

    ``agent_entrypoint`` is the subject's declaration of what its agent.loop driver invokes
    (ADR-0033); only rubric v2's agent checks read it."""
    _check_inputs(repeats)
    manifest = repeats[0].manifest
    scenario = load_scenario(
        manifest["scenario"]["id"],
        manifest["scenario"]["version"],
        manifest_api(manifest["scenario"]),
    )
    truth: Truth = scenario["truth"]
    checks = checks_for(rubric, scenario["id"])
    evaluate = _engine(rubric, truth, agent_entrypoint)
    unknown = sorted(not_applicable - {c["id"] for c in checks})
    if unknown:
        raise ScoringError(f"declared not applicable but not in this scenario: {unknown}")
    for check in checks:
        if check["id"] in not_applicable:
            continue
        if truth_keys(check) & unreported_keys(truth):
            raise ScoringError(
                f"check {check['id']}: the API does not report its values; "
                "the subject must declare it not applicable"
            )
        if truth_keys(check) - available_truth(truth):
            raise ScoringError(f"check {check['id']}: scenario truth lacks its values")

    entries: list[Doc] = []
    for check in checks:
        if check["id"] in not_applicable:
            verdicts = [(Verdict("not_applicable"), Verdict("not_applicable"))] * len(repeats)
        else:
            verdicts = [evaluate(check, r) for r in repeats]
        backed = check["spec_backing"] != "none"
        entries.append(
            {
                "id": check["id"],
                "spec_backing": check["spec_backing"],
                "capability": _combine([v[0] for v in verdicts]),
                "conformance": _combine([v[1] for v in verdicts]) if backed else None,
            }
        )

    result: Doc = {
        "schema": "canitrace.result/1",
        "subject": {
            "id": manifest["subject"]["id"],
            "language": manifest["subject"]["language"],
            "version": manifest["subject"]["package"]["version"],
        },
        "layer": manifest["layer"]["id"],
        "scenario": dict(manifest["scenario"]),
        "inputs": {
            "evidence": [digest(r.index) for r in repeats],
            "rubric": rubric["version"],
            "semconv": rubric["semconv"],
            "scorer": {"version": scorer_version, "commit": scorer_commit},
        },
        "checks": sorted(entries, key=lambda c: c["id"]),
    }
    validate(result)
    return result
