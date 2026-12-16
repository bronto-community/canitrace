"""Canonical form, digests and validation of canitrace documents (ADR-0009)."""

import hashlib
import json
import re
from functools import cache
from importlib.resources import files
from typing import Any, cast

from jsonschema import Draft202012Validator, ValidationError

KINDS = (
    "run-manifest",
    "evidence-index",
    "result",
    "rubric",
    "scenario",
    "subject",
    "recipe",
    "recipe-index",
    "eval",
)
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_SCHEMA_TAG = re.compile(r"^canitrace\.(?P<kind>[a-z-]+)/(?P<version>[1-9][0-9]*)$")


class DocumentError(ValueError):
    """A document does not match its schema or breaks a rule checked in code."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _reject_unsupported(value: object, where: str) -> None:
    if isinstance(value, float):
        raise TypeError(f"{where}: floats are not allowed in canitrace documents")
    if isinstance(value, dict):
        for key, item in cast(dict[object, object], value).items():
            if not isinstance(key, str):
                raise TypeError(f"{where}: keys must be strings")
            _reject_unsupported(item, f"{where}/{key}")
    elif isinstance(value, list):
        for index, item in enumerate(cast(list[object], value)):
            _reject_unsupported(item, f"{where}/{index}")
    elif value is not None and not isinstance(value, str | int | bool):
        raise TypeError(f"{where}: unsupported type {type(value).__name__}")


def canonical_json(document: object) -> bytes:
    """Serialise sorted, compact, UTF-8, with one trailing newline. Floats are refused."""
    _reject_unsupported(document, "")
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8") + b"\n"


def digest(document: object) -> str:
    """SHA-256 of the canonical form, as lowercase hex."""
    return hashlib.sha256(canonical_json(document)).hexdigest()


@cache
def load_schema(kind: str, version: int) -> dict[str, Any]:
    if kind not in KINDS:
        raise DocumentError([f"unknown document kind {kind!r}"])
    resource = files("canitrace.schemas").joinpath(f"{kind}.v{version}.json")
    if not resource.is_file():
        raise DocumentError([f"no schema for {kind} version {version}"])
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))


def _schema_problems(document: dict[str, Any], schema: dict[str, Any]) -> list[str]:
    validator = Draft202012Validator(schema)
    found = cast(list[ValidationError], list(validator.iter_errors(document)))  # pyright: ignore[reportUnknownMemberType]
    errors = sorted(found, key=lambda e: [str(p) for p in e.absolute_path])
    return [f"/{'/'.join(str(p) for p in e.absolute_path)}: {e.message}" for e in errors]


def _sorted_unique(values: list[str], what: str) -> list[str]:
    if len(set(values)) != len(values):
        return [f"{what} must be unique"]
    if values != sorted(values):
        return [f"{what} must be sorted"]
    return []


def _rubric_problems(document: dict[str, Any]) -> list[str]:
    problems = _sorted_unique([c["id"] for c in document["checks"]], "check ids")
    truth_keys = load_schema("rubric", 1)["$defs"]["truth_key"]["enum"]
    for check in document["checks"]:
        probe = check["probe"]
        canonical = probe.get("attribute") or probe.get("metric")
        aliases = [a["name"] for a in probe.get("aliases", [])]
        if len(set(aliases)) != len(aliases) or canonical in aliases:
            problems.append(f"check {check['id']}: aliases must be unique, not the canonical name")
        if probe["type"] == "span_name":
            unknown = set(_PLACEHOLDER.findall(probe["expect"])) - set(truth_keys)
            if unknown:
                problems.append(f"check {check['id']}: unknown placeholders {sorted(unknown)}")
        problems += _rubric_v2_check_problems(document, check)
    if document["semconv"] in document.get("semconv_also", []):
        problems.append("/semconv_also: the target is not another version")
    return problems


def _rubric_v2_check_problems(rubric: dict[str, Any], check: dict[str, Any]) -> list[str]:
    """Rules for the rubric v2 fields of one check (ADR-0033)."""
    problems: list[str] = []
    probe = check["probe"]
    span = check.get("span", "call")
    if span != "call" and f"{span}_span" not in rubric:
        problems.append(
            f"check {check['id']}: reads {span} spans, but the rubric has no {span}_span"
        )
    span_probes = ("span_attribute", "span_kind", "span_name", "span_status", "span_count")
    if span != "call" and probe["type"] not in (*span_probes, "metric_readings"):
        problems.append(f"check {check['id']}: a {probe['type']} probe reads no {span} spans")
    if probe["type"] == "span_count" and ("value" in probe["expect"]) != (span == "agent"):
        problems.append(f"check {check['id']}: a fixed count is for root agent spans only")
    if probe["type"] == "metric_readings":
        versions = [r["semconv"] for r in probe["readings"]]
        known = {rubric["semconv"], *rubric.get("semconv_also", [])}
        if len(set(versions)) != len(versions):
            problems.append(f"check {check['id']}: one reading per version")
        if set(versions) - known:
            problems.append(f"check {check['id']}: readings of unknown versions")
    if probe["type"] == "duplicates" and "counters" in probe and probe["of"] != "metric":
        problems.append(f"check {check['id']}: counters are for duplicate metrics only")
    return problems


TURN_KEYS = ("cache_read_input_tokens", "equivalents", "error", "finish_reasons", "response_id")
"""Per-call truth keys that a scenario with turns gives per turn or not at all (ADR-0033)."""


def _scenario_problems(document: dict[str, Any]) -> list[str]:
    """The rules of ADR-0033 for a scenario with turns, tools or an agent."""
    truth = document["truth"]
    problems: list[str] = []
    tools = cast(list[str], truth.get("tools", []))
    if len(set(tools)) != len(tools):
        problems.append("/truth/tools must be unique")
    turns = cast(list[dict[str, Any]] | None, truth.get("turns"))
    if turns is None:
        if "tool_call_id" in truth.get("unreported", []):
            problems.append("/truth/unreported: tool_call_id needs turns with tool calls")
        return problems
    if truth["calls"] != len(turns):
        problems.append(f"/truth/calls: {truth['calls']}, but there are {len(turns)} turns")
    for key in ("input_tokens", "output_tokens"):
        total = sum(t[key] for t in turns)
        if truth.get(key) != total:
            problems.append(f"/truth/{key} must be the total over the turns, {total}")
    given = sorted(k for k in TURN_KEYS if k in truth)
    if given:
        problems.append(f"/truth: {given} are given per turn, not for the whole scenario")
    unreported = set(truth.get("unreported", []))
    calls = [call for turn in turns for call in turn.get("tool_calls", [])]
    for index, turn in enumerate(turns):
        if ("response_id" in turn) == ("response_id" in unreported):
            state = "unreported" if "response_id" in unreported else "reported"
            problems.append(f"/truth/turns/{index}: response_id is {state}")
    unknown = sorted({c["name"] for c in calls} - set(tools))
    if unknown:
        problems.append(f"/truth/tools does not declare {unknown}")
    ids = [c["id"] for c in calls if "id" in c]
    if len(set(ids)) != len(ids):
        problems.append("/truth/turns: tool call ids must be unique")
    if calls and ids and len(ids) != len(calls):
        problems.append("/truth/turns: either every tool call has an id or none has")
    if bool(calls and not ids) != ("tool_call_id" in unreported):
        problems.append("/truth/unreported: tool_call_id exactly when no tool call has an id")
    if turns[-1].get("tool_calls"):
        problems.append("/truth/turns: the last turn answers, it calls no tool")
    return problems


def _subject_problems(document: dict[str, Any]) -> list[str]:
    problems = _sorted_unique(document["scenarios"], "scenarios")
    problems += _sorted_unique([n["check"] for n in document["not_applicable"]], "not_applicable")
    skipped = [s["scenario"] for s in document.get("skipped", [])]
    problems += _sorted_unique(skipped, "skipped scenarios")
    both = sorted(set(skipped) & set(document["scenarios"]))
    if both:
        problems.append(f"/skipped: {both} are both run and skipped")
    if "agent_entrypoint" in document and "agent.loop" not in document["scenarios"]:
        problems.append("/agent_entrypoint: the subject does not run agent.loop")
    beta = [b["scenario"] for b in document.get("beta", [])]
    problems += _sorted_unique(beta, "beta scenarios")
    not_run = sorted(set(beta) - set(document["scenarios"]))
    if not_run:
        problems.append(f"/beta: {not_run} are not run")
    for layer_id, layer in sorted(document["layers"].items()):
        if layer_id in ("L0", "L1") and layer["packages"]:
            problems.append(f"/layers/{layer_id}/packages: native layers take no packages")
        reserved = sorted(n for n in layer["config"] if n.startswith("CANITRACE_"))
        if reserved:
            problems.append(f"/layers/{layer_id}/config: CANITRACE_ names are reserved: {reserved}")
    return problems


def _rule_problems(kind: str, document: dict[str, Any]) -> list[str]:
    if kind == "run-manifest":
        repeat = document["repeat"]
        if repeat["index"] >= repeat["of"]:
            return ["/repeat: index must be below of"]
        if document["layer"]["id"] in ("L0", "L1") and document["layer"]["packages"]:
            return ["/layer/packages: native layers L0 and L1 take no packages"]
        return []
    if kind == "evidence-index":
        problems = _sorted_unique([a["path"] for a in document["artifacts"]], "artifact paths")
        if document["finished_at"] < document["started_at"]:
            problems.append("/finished_at: before started_at")
        return problems
    if kind == "rubric":
        return _rubric_problems(document)
    if kind == "scenario":
        return _scenario_problems(document)
    if kind in ("recipe", "eval"):
        return []
    if kind == "recipe-index":
        problems: list[str] = []
        for ecosystem, names in document["packages"].items():
            problems += _sorted_unique(list(names), f"{ecosystem} names")
            for name, entries in names.items():
                subjects = [e["subject"] for e in entries]
                problems += _sorted_unique(subjects, f"{ecosystem} {name} subjects")
        return problems
    if kind == "subject":
        return _subject_problems(document)
    problems = _sorted_unique([c["id"] for c in document["checks"]], "check ids")
    repeats = len(document["inputs"]["evidence"])
    for check in document["checks"]:
        for axis in ("capability", "conformance"):
            outcome = cast(dict[str, Any] | None, check[axis])
            per_repeat = cast(list[str] | None, outcome.get("per_repeat") if outcome else None)
            if per_repeat is not None:
                if len(per_repeat) != repeats:
                    problems.append(f"check {check['id']}: {axis} per_repeat length != repeats")
                elif len(set(per_repeat)) == 1:
                    problems.append(f"check {check['id']}: {axis} is flaky but repeats agree")
    return problems


def validate(document: object) -> str:
    """Validate a document against the schema it names and the rules in code.

    Returns its kind. Raises DocumentError listing every problem found.
    """
    if not isinstance(document, dict):
        raise DocumentError(["a document must be a JSON object"])
    doc = cast(dict[str, Any], document)
    tag = doc.get("schema")
    match = _SCHEMA_TAG.match(tag) if isinstance(tag, str) else None
    if match is None:
        raise DocumentError(["/schema: missing or not of the form canitrace.<kind>/<version>"])
    kind = match["kind"]
    problems = _schema_problems(doc, load_schema(kind, int(match["version"])))
    if problems:
        raise DocumentError(problems)
    problems = _rule_problems(kind, doc)
    if problems:
        raise DocumentError(problems)
    return kind
