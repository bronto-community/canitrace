"""Load the packaged rubrics and scenarios and check that they fit together (ADR-0010)."""

import json
import re
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Any, cast

from canitrace.documents import DocumentError, validate

Doc = dict[str, Any]

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


DEFAULT_API = "openai.chat_completions"
"""The API of ``<id>.v<version>.json``. Every other API's document is
``<id>.v<version>.<api>.json`` (ADR-0018)."""


def scenario_file(scenario_id: str, version: int, api: str = DEFAULT_API) -> str:
    suffix = "" if api == DEFAULT_API else f".{api}"
    return f"{scenario_id}.v{version}{suffix}.json"


@cache
def load_scenario(scenario_id: str, version: int, api: str = DEFAULT_API) -> Doc:
    """One scenario as one API speaks it: its own true values (ADR-0010, ADR-0018)."""
    resource = files("canitrace.scenarios").joinpath(scenario_file(scenario_id, version, api))
    if not resource.is_file():
        raise DocumentError([f"no scenario {scenario_id} version {version} for {api}"])
    scenario = cast(Doc, json.loads(resource.read_text(encoding="utf-8")))
    validate(scenario)
    if (scenario["id"], scenario["version"], scenario["api"]) != (scenario_id, version, api):
        raise DocumentError([f"{resource.name}: id, version or api does not match the file name"])
    unreported = unreported_keys(scenario["truth"])
    if sorted(unreported) != list(scenario["truth"].get("unreported", [])):
        raise DocumentError([f"{resource.name}: unreported must be sorted"])
    if unreported & set(scenario["truth"]):
        raise DocumentError([f"{resource.name}: a truth key is both given and unreported"])
    return scenario


def unreported_keys(truth: Mapping[str, Any]) -> frozenset[str]:
    """Truth keys the scenario's API does not report, so no telemetry can carry them
    (ADR-0022). A check that needs one is not applicable to every subject speaking that API."""
    return frozenset(truth.get("unreported", ()))


def scenario_apis(scenario_id: str, version: int) -> list[str]:
    """Every API a scenario version has a document for, sorted."""
    pattern = re.compile(rf"{re.escape(scenario_id)}\.v{version}(\.(?P<api>[a-z0-9_.]+))?\.json")
    apis = {
        match["api"] or DEFAULT_API
        for resource in files("canitrace.scenarios").iterdir()
        if (match := pattern.fullmatch(resource.name))
    }
    return sorted(apis)


def manifest_api(scenario: Doc) -> str:
    """The API of a run manifest's or result's ``scenario``; absent means the default."""
    return cast(str, scenario.get("api", DEFAULT_API))


def scenario_versions() -> dict[str, int]:
    """The latest packaged version of every scenario."""
    latest: dict[str, int] = {}
    for resource in files("canitrace.scenarios").iterdir():
        match = re.fullmatch(r"(?P<id>.+)\.v(?P<version>[1-9][0-9]*)\.json", resource.name)
        if match:
            version = int(match["version"])
            latest[match["id"]] = max(version, latest.get(match["id"], 0))
    return latest


def truth_keys(check: Doc) -> set[str]:
    """The scenario truth values a check compares against."""
    probe = check["probe"]
    if probe["type"] == "metric_readings":
        measures = [m for r in probe["readings"] for m in r["measures"]]
        keys = {k for m in measures for k in _expect_keys(m["expect"])}
        return keys | {m["filter"]["truth"] for m in measures if "truth" in m.get("filter", {})}
    if probe["type"] == "duplicates":
        # A counter's truth key is read only where the scenario has it (chat.error has no tokens).
        return {"calls"} if probe["of"] == "metric" else set()
    if probe["type"] in ("span_tree", "service_name", "scope_name"):
        return set()
    expect = probe["expect"]
    if probe["type"] == "span_name":
        return set(_PLACEHOLDER.findall(expect))
    if probe["type"] in ("span_kind", "span_status"):
        return set()
    return _expect_keys(expect)


def _expect_keys(expect: Doc) -> set[str]:
    if "truth" in expect:
        return {expect["truth"]}
    if "count" in expect:
        return {expect["count"]}
    if "sum" in expect:
        return {expect["sum"]}
    if "sum_by" in expect:
        return set(expect["sum_by"]["values"].values())
    return set()


def tool_calls(truth: Mapping[str, Any]) -> list[Doc]:
    """The tool calls of a scenario's turns, in order (ADR-0033)."""
    turns = cast(list[Doc], truth.get("turns", []))
    return [call for turn in turns for call in cast(list[Doc], turn.get("tool_calls", []))]


def available_truth(truth: Mapping[str, Any]) -> frozenset[str]:
    """The truth keys a check can compare against: the scenario's, those every turn gives, and
    those the scorer derives from them (ADR-0033): tool_calls, the tool call's tool_name and
    tool_call_id where the tool calls have ids, and agent_operation for an agent's name."""
    keys = set(truth)
    turns = cast(list[Doc], truth.get("turns", []))
    if turns:
        common = set[str](turns[0]).intersection(*turns[1:])
        keys |= common - {"tool_calls"}
    calls = tool_calls(truth)
    if calls:
        keys |= {"tool_calls", "tool_name"}
        if all("id" in c for c in calls):
            keys.add("tool_call_id")
    if "agent_name" in truth:
        keys.add("agent_operation")
    return frozenset(keys)


@cache
def load_rubric(version: str) -> Doc:
    """A packaged rubric, validated, with every scenario it names checked to supply its truth."""
    resource = files("canitrace.rubrics").joinpath(f"v{version}.toml")
    if not resource.is_file():
        raise DocumentError([f"no rubric version {version}"])
    rubric = tomllib.loads(resource.read_text(encoding="utf-8"))
    validate(rubric)
    if rubric["version"] != version:
        raise DocumentError([f"{resource.name}: version does not match the file name"])
    latest = scenario_versions()
    problems: list[str] = []
    for check in rubric["checks"]:
        for scenario_id in check["scenarios"]:
            if scenario_id not in latest:
                problems.append(f"check {check['id']}: unknown scenario {scenario_id}")
                continue
            for api in scenario_apis(scenario_id, latest[scenario_id]):
                truth = load_scenario(scenario_id, latest[scenario_id], api)["truth"]
                absent = truth_keys(check) - available_truth(truth) - unreported_keys(truth)
                if absent:
                    problems.append(
                        f"check {check['id']}: scenario {scenario_id} ({api}) has no "
                        f"{sorted(absent)}"
                    )
    if problems:
        raise DocumentError(problems)
    return rubric


def rubric_versions() -> list[str]:
    """Every packaged rubric version, sorted."""
    found = (
        re.fullmatch(r"v(?P<version>[0-9A-Za-z][0-9A-Za-z.+_-]*)\.toml", r.name)
        for r in files("canitrace.rubrics").iterdir()
    )
    return sorted(m["version"] for m in found if m)


def known_checks() -> frozenset[str]:
    """The check ids of every packaged rubric. A subject may declare any of them not applicable;
    each rubric applies the declarations of its own checks (ADR-0009, ADR-0033)."""
    return frozenset(c["id"] for v in rubric_versions() for c in load_rubric(v)["checks"])


def rubric_of(result: Mapping[str, Any]) -> Doc:
    """The rubric a result was scored with, by its own rubric value: a result keeps the rubric
    it was scored with until it is scored again (ADR-0033)."""
    return load_rubric(cast(str, result["inputs"]["rubric"]))


def checks_for(rubric: Doc, scenario_id: str) -> list[Doc]:
    """The checks a rubric applies to one scenario, in id order."""
    return [c for c in rubric["checks"] if scenario_id in c["scenarios"]]
