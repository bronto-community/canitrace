import copy
import tomllib
from importlib.resources import files
from typing import Any

import pytest

from canitrace.documents import DocumentError, validate
from canitrace.rubric import (
    available_truth,
    checks_for,
    known_checks,
    load_rubric,
    load_scenario,
    rubric_versions,
    scenario_versions,
    truth_keys,
)

Doc = dict[str, Any]


def raw_rubric() -> Doc:
    return tomllib.loads(files("canitrace.rubrics").joinpath("v1.toml").read_text("utf-8"))


def test_packaged_rubric_loads() -> None:
    rubric = load_rubric("1")
    assert rubric["semconv"] == "1.41.0"
    assert len(rubric["checks"]) == 16


def test_every_packaged_scenario_loads() -> None:
    versions = scenario_versions()
    assert versions == {
        "agent.loop": 1,
        "chat.basic": 1,
        "chat.cached": 1,
        "chat.error": 1,
        "tool.call": 1,
    }
    for scenario_id, version in versions.items():
        assert load_scenario(scenario_id, version)["id"] == scenario_id


RUBRIC_2_SCENARIOS = frozenset({"agent.loop", "tool.call"})
"""Scenarios of ADR-0033 that land before rubric v2 scores them; rubric v1 lists none of them."""


def test_every_check_applies_to_some_scenario_and_every_scenario_has_checks() -> None:
    rubric = load_rubric("1")
    for scenario_id in scenario_versions():
        assert bool(checks_for(rubric, scenario_id)) is (scenario_id not in RUBRIC_2_SCENARIOS)


def test_rubric_versions_and_known_checks() -> None:
    assert rubric_versions() == ["1", "2"]
    every = {c["id"] for v in ("1", "2") for c in load_rubric(v)["checks"]}
    assert known_checks() == every
    assert {"span.single", "agent.tree", "dup.propagation"} <= known_checks()


def test_rubric_2_truth_keys() -> None:
    by_id = {c["id"]: c for c in load_rubric("2")["checks"]}
    assert truth_keys(by_id["metric.operation_duration"]) == {"calls", "operation"}
    assert truth_keys(by_id["metric.token_usage"]) == {"input_tokens", "output_tokens"}
    assert truth_keys(by_id["metric.tool_duration"]) == {"tool_calls"}
    assert truth_keys(by_id["tool.call_id"]) == {"tool_call_id"}
    assert truth_keys(by_id["tool.operation"]) == set()
    assert truth_keys(by_id["agent.span_name"]) == {"agent_operation", "agent_name"}
    assert truth_keys(by_id["dup.metric"]) == {"calls"}
    assert truth_keys(by_id["dup.propagation"]) == set()
    assert truth_keys(by_id["agent.tree"]) == set()


def test_available_truth_includes_turn_and_derived_keys() -> None:
    agent = available_truth(load_scenario("agent.loop", 1)["truth"])
    assert {"response_id", "finish_reasons", "tool_calls", "tool_name", "tool_call_id"} <= agent
    assert "agent_operation" in agent
    bedrock = available_truth(load_scenario("agent.loop", 1, "aws.bedrock.converse")["truth"])
    assert "response_id" not in bedrock
    chat = available_truth(load_scenario("chat.basic", 1)["truth"])
    assert not {"tool_calls", "tool_name", "agent_operation"} & chat


def test_cached_input_tokens_include_cache_reads() -> None:
    truth = load_scenario("chat.cached", 1)["truth"]
    assert truth["input_tokens"] > truth["cache_read_input_tokens"] > 0


def test_unknown_rubric_or_scenario_version() -> None:
    with pytest.raises(DocumentError):
        load_rubric("999")
    with pytest.raises(DocumentError):
        load_scenario("chat.basic", 999)


def test_truth_keys() -> None:
    by_id = {c["id"]: c for c in load_rubric("1")["checks"]}
    assert truth_keys(by_id["span.name"]) == {"operation", "request_model"}
    assert truth_keys(by_id["span.kind"]) == set()
    assert truth_keys(by_id["error.type"]) == set()
    assert truth_keys(by_id["metric.token_usage"]) == {"input_tokens", "output_tokens"}
    assert truth_keys(by_id["metric.operation_duration"]) == {"calls"}


def _check(doc: Doc, check_id: str) -> Doc:
    return next(c for c in doc["checks"] if c["id"] == check_id)


def _alias_is_canonical(doc: Doc) -> None:
    probe = _check(doc, "usage.input_tokens")["probe"]
    probe["aliases"].append({"name": probe["attribute"], "source": "x"})


def _duplicate_alias(doc: Doc) -> None:
    probe = _check(doc, "usage.input_tokens")["probe"]
    probe["aliases"].append(copy.deepcopy(probe["aliases"][0]))


def _unknown_placeholder(doc: Doc) -> None:
    _check(doc, "span.name")["probe"]["expect"] = "{operation} {model}"


def _unknown_truth(doc: Doc) -> None:
    _check(doc, "usage.input_tokens")["probe"]["expect"] = {"truth": "tokens"}


def _no_source(doc: Doc) -> None:
    del _check(doc, "usage.input_tokens")["probe"]["aliases"][0]["source"]


def _unsorted(doc: Doc) -> None:
    doc["checks"].reverse()


def _unknown_probe(doc: Doc) -> None:
    _check(doc, "span.kind")["probe"]["type"] = "span_colour"


def _float(doc: Doc) -> None:
    doc["checks"][0]["weight"] = 0.5


@pytest.mark.parametrize(
    "mutate",
    [
        _alias_is_canonical,
        _duplicate_alias,
        _unknown_placeholder,
        _unknown_truth,
        _no_source,
        _unsorted,
        _unknown_probe,
        _float,
    ],
)
def test_invalid_rubric_is_rejected(mutate: Any) -> None:
    doc = raw_rubric()
    validate(doc)
    mutate(doc)
    with pytest.raises(DocumentError):
        validate(doc)
