"""Load the packaged rubrics and scenarios and check that they fit together (ADR-0010)."""

import json
import re
import tomllib
from functools import cache
from importlib.resources import files
from typing import Any, cast

from canitrace.documents import DocumentError, validate

Doc = dict[str, Any]

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


@cache
def load_scenario(scenario_id: str, version: int) -> Doc:
    resource = files("canitrace.scenarios").joinpath(f"{scenario_id}.v{version}.json")
    if not resource.is_file():
        raise DocumentError([f"no scenario {scenario_id} version {version}"])
    scenario = cast(Doc, json.loads(resource.read_text(encoding="utf-8")))
    validate(scenario)
    if (scenario["id"], scenario["version"]) != (scenario_id, version):
        raise DocumentError([f"{resource.name}: id or version does not match the file name"])
    return scenario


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
    expect = probe["expect"]
    if probe["type"] == "span_name":
        return set(_PLACEHOLDER.findall(expect))
    if probe["type"] in ("span_kind", "span_status"):
        return set()
    if "truth" in expect:
        return {expect["truth"]}
    if "count" in expect:
        return {expect["count"]}
    if "sum_by" in expect:
        return set(expect["sum_by"]["values"].values())
    return set()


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
            truth = load_scenario(scenario_id, latest[scenario_id])["truth"]
            absent = truth_keys(check) - set(truth)
            if absent:
                problems.append(
                    f"check {check['id']}: scenario {scenario_id} has no {sorted(absent)}"
                )
    if problems:
        raise DocumentError(problems)
    return rubric


def checks_for(rubric: Doc, scenario_id: str) -> list[Doc]:
    """The checks a rubric applies to one scenario, in id order."""
    return [c for c in rubric["checks"] if scenario_id in c["scenarios"]]
