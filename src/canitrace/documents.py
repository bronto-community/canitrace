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
    return problems


def _subject_problems(document: dict[str, Any]) -> list[str]:
    problems = _sorted_unique(document["scenarios"], "scenarios")
    problems += _sorted_unique([n["check"] for n in document["not_applicable"]], "not_applicable")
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
    if kind in ("scenario", "recipe", "eval"):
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
