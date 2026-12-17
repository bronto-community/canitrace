"""The site under rubric 2 (ADR-0033): areas, what each check expects per turn, tool call and
agent, beta APIs as pre-release, skipped scenarios and the convention versions it reads."""

from dataclasses import replace
from typing import Any

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import load_schema
from canitrace.results import load_results
from canitrace.rubric import load_rubric, rubric_versions, scenario_apis, scenario_versions
from canitrace.site.agents import SCORED
from canitrace.site.checks import AREA_ICONS, AREAS, area, semconv_text
from canitrace.site.icons import ICONS
from canitrace.site.layer import expected, what_is_checked
from canitrace.site.recipe import CAVEAT_LENGTH, caveats
from canitrace.site.subject import in_sentence, sources
from canitrace.site.verdict import verdict
from tests.results_helpers import RESULTS

RUBRIC = load_rubric("2")


def _check(check_id: str) -> dict[str, Any]:
    return next(c for c in RUBRIC["checks"] if c["id"] == check_id)


def test_every_check_has_an_area_an_icon_and_a_schema_area() -> None:
    names = [a for a, _ in AREAS]
    enum = load_schema("recipe", 1)["$defs"]["area"]["enum"]
    for version in rubric_versions():
        for check in load_rubric(version)["checks"]:
            assert area(check["id"]) in names, check["id"]
            assert area(check["id"]) in enum, check["id"]
    assert set(AREA_ICONS) == set(names)
    assert all(name in ICONS for name, _ in AREA_ICONS.values())


def test_every_rubric_says_what_it_scores() -> None:
    assert set(SCORED) == set(rubric_versions())


@pytest.mark.parametrize("version", rubric_versions())
def test_every_check_says_what_it_expects_in_every_scenario_and_api(version: str) -> None:
    latest = scenario_versions()
    for check in load_rubric(version)["checks"]:
        assert not what_is_checked(check).startswith("Probe "), check["id"]
        for scenario_id in check["scenarios"]:
            scenario = (scenario_id, latest[scenario_id])
            for api in scenario_apis(*scenario):
                for entrypoint in ("agent", "workflow"):
                    assert expected(check, scenario, api, entrypoint), (check["id"], api)


def test_call_checks_expect_each_turn() -> None:
    found = expected(_check("call.finish_reasons"), ("tool.call", 1))
    assert found.startswith('turn 1: gen_ai.response.finish_reasons = ["tool_calls"]')
    assert 'turn 2: gen_ai.response.finish_reasons = ["stop"]' in found
    # The same value in every turn is said once.
    assert expected(_check("call.request_model"), ("tool.call", 1)) == (
        'gen_ai.request.model = "mock-chat"'
    )


def test_tool_checks_expect_each_tool_call() -> None:
    found = expected(_check("tool.call_id"), ("agent.loop", 1))
    assert found == (
        'tool call 1: gen_ai.tool.call.id = "call_canitrace_1"; '
        'tool call 2: gen_ai.tool.call.id = "call_canitrace_2"'
    )
    assert expected(_check("tool.count"), ("agent.loop", 1)) == "2 tool spans"
    assert expected(_check("tool.span_name"), ("agent.loop", 1)) == (
        "tool call 1: name execute_tool get_weather; tool call 2: name execute_tool get_time"
    )


def test_agent_checks_follow_the_entrypoint() -> None:
    check = _check("agent.span_name")
    assert expected(check, ("agent.loop", 1)) == "name invoke_agent weather_agent"
    assert expected(check, ("agent.loop", 1), agent_entrypoint="workflow") == (
        "name invoke_workflow weather_agent"
    )
    # The agent's tokens are the totals over the turns.
    assert expected(_check("agent.input_tokens"), ("agent.loop", 1)) == (
        "gen_ai.usage.input_tokens = 350"
    )


def test_metric_readings_name_both_versions() -> None:
    check = _check("metric.operation_duration")
    text = what_is_checked(check)
    assert "under genai-0.1.0, gen_ai.client.inference.duration" in text
    assert "under 1.41.0, gen_ai.client.operation.duration" in text
    assert expected(check, ("tool.call", 1)) == (
        "2 recordings of gen_ai.client.inference.duration or "
        "2 recordings of gen_ai.client.operation.duration"
    )


def test_semconv_names_what_the_rubric_also_reads() -> None:
    assert semconv_text(["1"], ["1.41.0"]) == "1.41.0"
    assert semconv_text(["2"], ["genai-0.1.0"]) == "genai-0.1.0 (also reads 1.41.0)"


def test_a_beta_api_makes_the_winner_pre_release() -> None:
    entries = [e for e in load_results(RESULTS) if e.subject_id == "openai-node"]
    plain = verdict(entries)
    assert plain is not None
    assert not plain.is_pre_release
    flagged = verdict(entries, {"chat.basic": "client.beta.example"})
    assert flagged is not None
    assert flagged.beta == (("chat.basic", "client.beta.example"),)
    assert flagged.is_pre_release
    # A beta scenario the results do not hold flags nothing.
    other = verdict(entries, {"chat.unmeasured": "client.beta.example"})
    assert other is not None
    assert not other.is_pre_release


def test_a_beta_api_is_a_pre_release_caveat() -> None:
    install: dict[str, Any] = {
        "packages": [],
        "requires": {"version": "1.0.0"},
        "ecosystem": "pypi",
    }
    expect: dict[str, Any] = {"gaps": [], "content": {}}
    found = caveats(install, "L0", expect, [("agent.loop", "client.beta.messages.tool_runner")])
    assert found == [
        {
            "kind": "pre-release",
            "text": (
                "Pre-release API: agent.loop runs client.beta.messages.tool_runner, which the "
                "SDK marks beta. Expect changes between releases."
            ),
        }
    ]


def test_a_long_list_of_pre_release_packages_is_cut_to_fit() -> None:
    """L3-auto's bootstrap can add a dozen pre-release instrumentations: name what fits."""

    def package(name: str) -> dict[str, Any]:
        return {"name": name, "version": "0.67b1", "role": "layer", "pre_release": True}

    names = [f"opentelemetry-instrumentation-library-{n:02}" for n in range(14)]
    install: dict[str, Any] = {
        "packages": [package(n) for n in names],
        "requires": {"version": "1.0.0"},
        "ecosystem": "pypi",
    }
    expect: dict[str, Any] = {"gaps": [], "content": {}}
    [found] = caveats(install, "L3-auto", expect)
    text = found["text"]
    assert len(text) <= CAVEAT_LENGTH
    assert text.startswith(f"Pre-release packages: {names[0]} 0.67b1, ")
    assert text.endswith(" more. Exact pins install them without --pre.")
    shown = text.count("0.67b1")
    assert f" and {14 - shown} more." in text
    few = caveats({**install, "packages": install["packages"][:2]}, "L3-auto", expect)
    assert few[0]["text"] == (
        f"Pre-release packages: {names[0]} 0.67b1, {names[1]} 0.67b1. "
        "Exact pins install them without --pre."
    )


def test_duplicate_call_spans_are_a_caveat_under_both_rubrics() -> None:
    install: dict[str, Any] = {
        "packages": [],
        "requires": {"version": "1.0.0"},
        "ecosystem": "pypi",
    }
    for check in ("span.single", "dup.call_span"):
        gap = {"check": check, "outcome": "fail", "observed": "2 call spans for 1 call"}
        found = caveats(install, "L0", {"gaps": [gap], "content": {}})
        assert [c["kind"] for c in found] == ["duplicate-spans"], check


def test_skipped_scenarios_are_shown_as_not_measured() -> None:
    subject = load_subject("openai-python")
    entries = [e for e in load_results(RESULTS) if e.subject_id == subject.id]
    shown = sources(entries, subject)
    assert "<dt>Not measured</dt>" in shown
    assert "<code>agent.loop</code>: The SDK does not run tools" in shown
    assert "Not measured" not in sources(entries, replace(subject, skipped={}))


def test_the_beta_declarations_are_loaded() -> None:
    assert load_subject("anthropic-python").beta == {
        "agent.loop": "client.beta.messages.tool_runner"
    }
    assert dict(load_subject("openai-python").beta) == {}


def test_a_setup_name_inside_a_sentence_keeps_its_proper_names() -> None:
    assert in_sentence("Built in, all options on") == "built in, all options on"
    assert in_sentence("OpenTelemetry zero-code bundle") == "OpenTelemetry zero-code bundle"
    assert in_sentence("eBPF instrumentation (OBI)") == "eBPF instrumentation (OBI)"
