import copy
import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from canitrace.documents import canonical_json, digest
from canitrace.otlp import Point, Span
from canitrace.rubric import load_rubric
from canitrace.scoring import Repeat, ScoringError, Verdict, lenient_equal, merge_streams, score
from tests import otlp_build as b

Doc = dict[str, Any]
FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = FIXTURES / "golden" / "scoring"
COMMIT = "c2f7d16a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
RUBRIC = load_rubric("1")

# --- telemetry as instrumentations emit it ------------------------------------------------

MODEL, ANSWERED = "mock-chat", "mock-chat-2026-12-01"
BASE = {
    "gen_ai.operation.name": "chat",
    "gen_ai.provider.name": "openai",
    "gen_ai.request.model": MODEL,
    "server.address": "mock.invalid",
}


def conformant_span(
    scenario: str = "basic", drop: str = "", changes: Mapping[str, object] | None = None
) -> dict[str, Any]:
    attrs: dict[str, object] = dict(BASE)
    if scenario != "error":
        attrs |= {
            "gen_ai.response.model": ANSWERED,
            "gen_ai.response.id": f"chatcmpl-canitrace-{scenario}-1",
            "gen_ai.response.finish_reasons": ["stop"],
            "gen_ai.usage.input_tokens": 1310 if scenario == "cached" else 23,
            "gen_ai.usage.output_tokens": 9 if scenario == "cached" else 7,
        }
    if scenario == "cached":
        attrs["gen_ai.usage.cache_read.input_tokens"] = 1280
    if scenario == "error":
        attrs["error.type"] = "RateLimitError"
    attrs |= changes or {}
    attrs.pop(drop, None)
    status = b.ERROR if scenario == "error" else b.UNSET
    return b.span(f"chat {MODEL}", attrs, status=status)


def conformant_metrics(input_tokens: int = 23, output_tokens: int = 7, calls: int = 1) -> bytes:
    common = {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "openai"}
    duration = b.histogram("gen_ai.client.operation.duration", "s", [(common, calls, 0.12)])
    usage = b.histogram(
        "gen_ai.client.token.usage",
        "{token}",
        [
            (common | {"gen_ai.token.type": "input"}, calls, float(input_tokens)),
            (common | {"gen_ai.token.type": "output"}, calls, float(output_tokens)),
        ],
    )
    return b.metrics([duration, usage])


def openinference_span() -> dict[str, Any]:
    return b.span(
        "ChatCompletion",
        {
            "openinference.span.kind": "LLM",
            "llm.system": "openai",
            "llm.model_name": ANSWERED,
            "llm.token_count.prompt": 23,
            "llm.token_count.completion": 7,
        },
        kind=b.INTERNAL,
    )


# --- documents around the telemetry -------------------------------------------------------


def manifest(scenario: str, index: int, of: int) -> Doc:
    doc = json.loads((FIXTURES / "documents" / "run-manifest.json").read_text("utf-8"))
    doc["scenario"] = {"id": scenario, "version": 1}
    doc["repeat"] = {"index": index, "of": of}
    doc["run_id"] = f"0193a6f2-6c1e-7a3b-9f10-2b6c4d8e0a{index:02d}"
    return doc


def evidence_index(run: Doc, traces: bytes | None, metrics: bytes | None) -> Doc:
    doc = json.loads((FIXTURES / "documents" / "evidence-index.json").read_text("utf-8"))
    doc["manifest_sha256"] = digest(run)
    doc["artifacts"] = [
        {
            "path": path,
            "kind": kind,
            "media_type": "application/jsonl",
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        for path, kind, data in (
            ("otlp/metrics.jsonl", "otlp-metrics", metrics),
            ("otlp/traces.jsonl", "otlp-traces", traces),
        )
        if data is not None
    ] or doc["artifacts"]
    return doc


def repeats(scenario: str, runs: Sequence[tuple[bytes | None, bytes | None]]) -> list[Repeat]:
    result: list[Repeat] = []
    for index, (traces, metrics) in enumerate(runs):
        run = manifest(scenario, index, len(runs))
        result.append(Repeat.from_otlp(run, evidence_index(run, traces, metrics), traces, metrics))
    return result


def run(scenario: str, runs: Sequence[tuple[bytes | None, bytes | None]], **kw: Any) -> Doc:
    return score(
        repeats(scenario, runs), rubric=RUBRIC, scorer_version="0.0.0", scorer_commit=COMMIT, **kw
    )


def checks(result: Doc) -> dict[str, Doc]:
    return {c["id"]: c for c in result["checks"]}


def outcomes(result: Doc, check_id: str) -> tuple[str, str | None]:
    check = checks(result)[check_id]
    conformance = check["conformance"]
    return check["capability"]["outcome"], conformance and conformance["outcome"]


# --- golden cases -------------------------------------------------------------------------

CASES: dict[str, tuple[str, list[tuple[bytes | None, bytes | None]], frozenset[str]]] = {
    "basic-conformant": (
        "chat.basic",
        [(b.traces(conformant_span()), conformant_metrics())],
        frozenset(),
    ),
    "basic-openinference": ("chat.basic", [(b.traces(openinference_span()), b"")], frozenset()),
    "basic-double-instrumented": (
        "chat.basic",
        [(b.traces(conformant_span(), conformant_span()), conformant_metrics(46, 14, calls=2))],
        frozenset(),
    ),
    "basic-flaky": (
        "chat.basic",
        [
            (b.traces(conformant_span()), conformant_metrics()),
            (b.traces(conformant_span()), conformant_metrics()),
            (b"", conformant_metrics()),
        ],
        frozenset(),
    ),
    "basic-unreadable": ("chat.basic", [(b"not json", None)], frozenset()),
    "basic-not-applicable": (
        "chat.basic",
        [(b.traces(conformant_span(drop="gen_ai.response.id")), conformant_metrics())],
        frozenset({"call.response_id"}),
    ),
    "cached-conformant": (
        "chat.cached",
        [(b.traces(conformant_span("cached")), conformant_metrics(1310, 9))],
        frozenset(),
    ),
    "cached-miscounted": (
        "chat.cached",
        [
            (
                b.traces(
                    conformant_span(
                        "cached",
                        changes={
                            "gen_ai.usage.input_tokens": 30,
                            "gen_ai.usage.cache_read.input_tokens": "1280",
                            "gen_ai.response.model": MODEL,
                            "gen_ai.response.finish_reasons": "stop",
                        },
                    )
                ),
                conformant_metrics(30, 9),
            )
        ],
        frozenset(),
    ),
    "error-conformant": (
        "chat.error",
        [
            (
                b.traces(conformant_span("error")),
                b.metrics(
                    [
                        b.histogram(
                            "gen_ai.client.operation.duration",
                            "s",
                            [
                                (
                                    {
                                        "gen_ai.operation.name": "chat",
                                        "gen_ai.provider.name": "openai",
                                        "error.type": "RateLimitError",
                                    },
                                    1,
                                    0.05,
                                )
                            ],
                        )
                    ]
                ),
            )
        ],
        frozenset(),
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_golden_result(case: str) -> None:
    scenario, runs, not_applicable = CASES[case]
    result = run(scenario, runs, not_applicable=not_applicable)
    text = json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path = GOLDEN / f"{case}.json"
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, "rerun with CANITRACE_UPDATE_GOLDEN=1"


@pytest.mark.parametrize("case", sorted(CASES))
def test_scoring_is_deterministic(case: str) -> None:
    scenario, runs, not_applicable = CASES[case]
    first = canonical_json(run(scenario, runs, not_applicable=not_applicable))
    second = canonical_json(run(scenario, runs, not_applicable=not_applicable))
    assert first == second


# --- the rules the golden cases rely on, stated one at a time -----------------------------


def test_conformant_telemetry_passes_everything() -> None:
    result = run(*CASES["basic-conformant"][:2])
    for check in result["checks"]:
        assert check["capability"]["outcome"] == "pass", check
        assert check["conformance"] is None or check["conformance"]["outcome"] == "pass", check


def test_aliases_count_for_capability_only() -> None:
    result = run(*CASES["basic-openinference"][:2])
    assert outcomes(result, "usage.input_tokens") == ("pass", "missing")
    assert checks(result)["usage.input_tokens"]["capability"]["observed"].endswith("(alias)")
    assert outcomes(result, "call.provider") == ("pass", "missing")
    assert outcomes(result, "call.request_model") == ("missing", "missing")
    assert outcomes(result, "span.kind") == ("fail", "fail")
    assert outcomes(result, "span.single") == ("pass", None)
    assert outcomes(result, "metric.token_usage") == ("missing", "missing")


def test_present_but_wrong_is_fail_not_missing() -> None:
    result = run(*CASES["cached-miscounted"][:2])
    assert outcomes(result, "usage.input_tokens") == ("fail", "fail")
    assert outcomes(result, "call.response_model") == ("fail", "fail")
    assert outcomes(result, "metric.token_usage") == ("fail", "fail")


def test_wrong_type_fails_conformance_but_not_capability() -> None:
    result = run(*CASES["cached-miscounted"][:2])
    assert outcomes(result, "usage.cache_read_input_tokens") == ("pass", "fail")
    assert outcomes(result, "call.finish_reasons") == ("pass", "fail")


def agent_span(attrs: Mapping[str, object] | None = None) -> dict[str, Any]:
    return b.span(
        "invoke_agent agent",
        {"gen_ai.operation.name": "invoke_agent", **(attrs or {})},
        kind=b.INTERNAL,
    )


def test_attribute_checks_read_the_call_span() -> None:
    traces = b.traces(agent_span(), conformant_span())
    result = run("chat.basic", [(traces, conformant_metrics())])
    assert outcomes(result, "usage.input_tokens") == ("pass", "pass")


def test_attribute_only_on_a_wrapper_span_fails() -> None:
    wrapper = agent_span({"gen_ai.usage.input_tokens": 23})
    call = conformant_span(drop="gen_ai.usage.input_tokens")
    result = run("chat.basic", [(b.traces(wrapper, call), conformant_metrics())])
    assert outcomes(result, "usage.input_tokens") == ("fail", "fail")
    check = checks(result)["usage.input_tokens"]
    detail = 'gen_ai.usage.input_tokens present only on non-call span "invoke_agent agent"'
    assert check["capability"]["observed"] == detail
    assert check["conformance"]["observed"] == detail


def test_attribute_on_no_span_is_missing() -> None:
    call = conformant_span(drop="gen_ai.usage.input_tokens")
    result = run("chat.basic", [(b.traces(agent_span(), call), conformant_metrics())])
    assert outcomes(result, "usage.input_tokens") == ("missing", "missing")


def test_double_instrumentation_is_caught() -> None:
    result = run(*CASES["basic-double-instrumented"][:2])
    assert outcomes(result, "span.single") == ("fail", None)
    assert checks(result)["span.single"]["capability"]["observed"] == "2 spans for 1 call"
    assert outcomes(result, "metric.operation_duration") == ("fail", "fail")


def test_disagreeing_repeats_are_flaky() -> None:
    result = run(*CASES["basic-flaky"][:2])
    check = checks(result)["usage.input_tokens"]
    assert check["capability"] == {"outcome": "flaky", "per_repeat": ["pass", "pass", "missing"]}
    assert outcomes(result, "metric.token_usage") == ("pass", "pass")


def test_unreadable_evidence_is_error_not_missing() -> None:
    result = run(*CASES["basic-unreadable"][:2])
    assert {c["capability"]["outcome"] for c in result["checks"]} == {"error"}


def test_not_applicable_is_only_what_is_declared() -> None:
    result = run(*CASES["basic-not-applicable"][:2], not_applicable=frozenset({"call.response_id"}))
    assert outcomes(result, "call.response_id") == ("not_applicable", "not_applicable")
    undeclared = run(*CASES["basic-not-applicable"][:2])
    assert outcomes(undeclared, "call.response_id") == ("missing", "missing")


def test_checks_follow_the_scenario() -> None:
    error = checks(run(*CASES["error-conformant"][:2]))
    assert "usage.input_tokens" not in error
    assert error["span.status_error"]["capability"]["outcome"] == "pass"
    assert error["error.type"]["conformance"]["outcome"] == "pass"
    assert "span.status_error" not in checks(run(*CASES["basic-conformant"][:2]))


def test_result_names_its_inputs() -> None:
    scenario, runs, _ = CASES["basic-flaky"]
    reps = repeats(scenario, runs)
    result = score(reps, rubric=RUBRIC, scorer_version="0.0.0", scorer_commit=COMMIT)
    assert result["inputs"]["evidence"] == [digest(r.index) for r in reps]
    assert (result["inputs"]["rubric"], result["inputs"]["semconv"]) == ("1", "1.41.0")
    assert result["subject"] == {"id": "example-sdk", "language": "python", "version": "1.2.3"}


# --- inputs that do not belong together ---------------------------------------------------


def _ok_repeats(count: int = 2) -> list[Repeat]:
    return repeats("chat.basic", [(b.traces(conformant_span()), conformant_metrics())] * count)


def _score(reps: list[Repeat], **kw: Any) -> Doc:
    return score(reps, rubric=RUBRIC, scorer_version="0.0.0", scorer_commit=COMMIT, **kw)


def test_no_repeats() -> None:
    with pytest.raises(ScoringError):
        _score([])


def test_index_of_another_manifest() -> None:
    first, second = _ok_repeats()
    with pytest.raises(ScoringError, match="another manifest"):
        _score([first, Repeat(second.manifest, first.index, second.spans, second.points)])


def test_repeats_out_of_order() -> None:
    first, second = _ok_repeats()
    with pytest.raises(ScoringError):
        _score([second, first])


def test_repeats_of_different_subjects() -> None:
    first, second = _ok_repeats()
    other = copy.deepcopy(second.manifest)
    other["subject"]["package"]["version"] = "9.9.9"
    index = evidence_index(other, None, None)
    with pytest.raises(ScoringError, match="differs"):
        _score([first, Repeat(other, index, second.spans, second.points)])


def test_declared_not_applicable_must_be_a_check_of_the_scenario() -> None:
    with pytest.raises(ScoringError):
        _score(_ok_repeats(1), not_applicable=frozenset({"span.status_error"}))


# --- small helpers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected", "equal"),
    [
        (23, 23, True),
        (23.0, 23, True),
        ("23", 23, True),
        (True, 1, False),
        ("x", 23, False),
        (("stop",), ["stop"], True),
        ("stop", ["stop"], True),
        ('["stop"]', ["stop"], True),
        ("stop,length", ["stop", "length"], False),
        (("chat",), "chat", True),
        ("chat", "chat", True),
        ("Chat", "chat", False),
    ],
)
def testlenient_equal(value: Any, expected: Any, equal: bool) -> None:
    assert lenient_equal(value, expected) is equal


def _point(time: int, count: int, temporality: str) -> Point:
    return Point("m", "histogram", "s", temporality, time, {"a": "x"}, count, float(count), None)


def test_cumulativemerge_streams_keep_the_latest_point() -> None:
    (stream,) = merge_streams([_point(2, 3, "cumulative"), _point(1, 1, "cumulative")])
    assert stream.count == 3


def test_deltamerge_streams_add_up() -> None:
    (stream,) = merge_streams([_point(1, 1, "delta"), _point(2, 2, "delta")])
    assert (stream.count, stream.sum) == (3, 3.0)


def test_verdict_defaults() -> None:
    assert Verdict("pass").observed is None
    assert Span("s", "CLIENT", "UNSET", {}).attributes == {}
