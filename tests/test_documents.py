import copy
import hashlib
import json
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from canitrace.documents import KINDS, DocumentError, canonical_json, digest, validate

FIXTURES = Path(__file__).parent / "fixtures" / "documents"
SCHEMAS = files("canitrace.schemas")

Doc = dict[str, Any]


def load(kind: str) -> Doc:
    return json.loads((FIXTURES / f"{kind}.json").read_text(encoding="utf-8"))


# --- canonical form and digests -----------------------------------------------------------


def test_canonical_json_sorts_keys_and_is_compact() -> None:
    assert canonical_json({"b": 1, "a": [True, None, "x"]}) == b'{"a":[true,null,"x"],"b":1}\n'


def test_canonical_json_keeps_unicode_as_utf8() -> None:
    assert canonical_json({"k": "é"}) == '{"k":"é"}\n'.encode()


def test_canonical_json_ignores_input_key_order() -> None:
    assert canonical_json({"a": 1, "b": {"d": 2, "c": 3}}) == canonical_json(
        {"b": {"c": 3, "d": 2}, "a": 1}
    )


@pytest.mark.parametrize(
    "value",
    [{"x": 1.0}, {"x": [0.5]}, {"x": float("nan")}, {1: "non-string key"}, {"x": (1, 2)}],
)
def test_canonical_json_refuses_unsupported_values(value: object) -> None:
    with pytest.raises(TypeError):
        canonical_json(value)


def test_digest_is_sha256_of_canonical_form() -> None:
    doc = {"z": 1, "a": "b"}
    assert digest(doc) == hashlib.sha256(b'{"a":"b","z":1}\n').hexdigest()


# --- schemas themselves -------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_schema_is_valid_draft_2020_12(kind: str) -> None:
    schema = json.loads(SCHEMAS.joinpath(f"{kind}.v1.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)


def test_frozen_schemas_are_unchanged() -> None:
    for line in SCHEMAS.joinpath("FROZEN").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        expected, name = line.split()
        actual = hashlib.sha256(SCHEMAS.joinpath(name).read_bytes()).hexdigest()
        assert actual == expected, f"{name} is frozen and must not change; add a new version"


# --- valid examples -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_example_is_valid(kind: str) -> None:
    assert validate(load(kind)) == kind


def test_single_repeat_result_needs_no_per_repeat() -> None:
    doc = load("result")
    doc["inputs"]["evidence"] = doc["inputs"]["evidence"][:1]
    doc["checks"] = [c for c in doc["checks"] if c["capability"]["outcome"] != "flaky"]
    validate(doc)


# --- invalid documents --------------------------------------------------------------------


def _set(path: str, value: object) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        *parents, last = path.split(".")
        target: Any = doc
        for part in parents:
            target = target[int(part)] if part.isdigit() else target[part]
        if last.isdigit():
            target[int(last)] = value
        else:
            target[last] = value

    return mutate


def _delete(path: str) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        *parents, last = path.split(".")
        target: Any = doc
        for part in parents:
            target = target[int(part)] if part.isdigit() else target[part]
        del target[last]

    return mutate


def _reverse(path: str) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        doc[path].reverse()

    return mutate


def _duplicate_first(path: str) -> Callable[[Doc], None]:
    def mutate(doc: Doc) -> None:
        doc[path].insert(0, copy.deepcopy(doc[path][0]))

    return mutate


INVALID: list[tuple[str, str, Callable[[Doc], None]]] = [
    # run manifest
    ("run-manifest", "unknown field", _set("extra", 1)),
    ("run-manifest", "missing harness", _delete("harness")),
    ("run-manifest", "short commit", _set("harness.commit", "c2f7d16")),
    ("run-manifest", "local time", _set("created_at", "2026-12-07T10:00:00+01:00")),
    ("run-manifest", "fractional seconds", _set("created_at", "2026-12-07T09:00:00.5Z")),
    ("run-manifest", "L4 is never run", _set("layer.id", "L4")),
    ("run-manifest", "native layer with packages", _set("layer.id", "L0")),
    ("run-manifest", "nested config value", _set("layer.config", {"A": {"b": 1}})),
    ("run-manifest", "scenario version 0", _set("scenario.version", 0)),
    ("run-manifest", "upper-case subject id", _set("subject.id", "Example")),
    ("run-manifest", "image tag, not digest", _set("environment.image_digest", "python:3")),
    ("run-manifest", "repeat index out of range", _set("repeat.index", 3)),
    ("run-manifest", "wrong schema version", _set("schema", "canitrace.run-manifest/2")),
    ("run-manifest", "no schema tag", _delete("schema")),
    # evidence index
    ("evidence-index", "no artifacts", _set("artifacts", [])),
    ("evidence-index", "unknown kind", _set("artifacts.0.kind", "screenshot")),
    ("evidence-index", "parent path", _set("artifacts.0.path", "../etc/passwd")),
    ("evidence-index", "absolute path", _set("artifacts.0.path", "/etc/passwd")),
    ("evidence-index", "dot segment", _set("artifacts.0.path", "mock/./journal.jsonl")),
    ("evidence-index", "negative size", _set("artifacts.0.size_bytes", -1)),
    ("evidence-index", "upper-case digest", _set("manifest_sha256", "A" * 64)),
    ("evidence-index", "unsorted artifacts", _reverse("artifacts")),
    ("evidence-index", "duplicate artifact", _duplicate_first("artifacts")),
    ("evidence-index", "finished before start", _set("finished_at", "2026-12-07T08:00:00Z")),
    # result
    ("result", "wall-clock field", _set("scored_at", "2026-12-07T09:00:00Z")),
    ("result", "no evidence", _set("inputs.evidence", [])),
    ("result", "unknown outcome", _set("checks.2.capability.outcome", "ok")),
    ("result", "conformance without backing", _set("checks.0.conformance", {"outcome": "pass"})),
    ("result", "backed check without conformance", _set("checks.2.conformance", None)),
    ("result", "flaky without per_repeat", _delete("checks.1.capability.per_repeat")),
    (
        "result",
        "per_repeat on settled outcome",
        _set("checks.2.capability.per_repeat", ["pass", "pass", "pass"]),
    ),
    ("result", "per_repeat wrong length", _set("checks.1.capability.per_repeat", ["pass", "fail"])),
    (
        "result",
        "flaky but repeats agree",
        _set("checks.1.capability.per_repeat", ["pass", "pass", "pass"]),
    ),
    ("result", "flaky inside per_repeat", _set("checks.1.capability.per_repeat.0", "flaky")),
    ("result", "unsorted checks", _reverse("checks")),
    ("result", "duplicate check", _duplicate_first("checks")),
    ("result", "bad check id", _set("checks.2.id", "Usage.Input")),
    ("result", "long observed note", _set("checks.2.capability.observed", "x" * 201)),
    # subject catalogue entry
    ("subject", "unknown field", _set("extra", 1)),
    ("subject", "L4 is never run", _set("layers.L4", {})),
    (
        "subject",
        "native layer with packages",
        _set("layers.L0.packages", [{"ecosystem": "pypi", "name": "x", "version": "1"}]),
    ),
    ("subject", "reserved config", _set("layers.L3.config", {"CANITRACE_SCENARIO": "x"})),
    ("subject", "config name not an env var", _set("layers.L3.config", {"A.B": 1})),
    ("subject", "lock outside the subject", _set("layers.L0.lock", "../other/requirements.txt")),
    ("subject", "absolute lock", _set("layers.L0.lock", "/etc/passwd")),
    ("subject", "unsorted scenarios", _reverse("scenarios")),
    ("subject", "duplicate not_applicable", _duplicate_first("not_applicable")),
    ("subject", "not_applicable without reason", _delete("not_applicable.0.reason")),
    ("subject", "no layers", _set("layers", {})),
]


@pytest.mark.parametrize(
    ("kind", "mutate"),
    [pytest.param(kind, mutate, id=f"{kind}: {name}") for kind, name, mutate in INVALID],
)
def test_invalid_document_is_rejected(kind: str, mutate: Callable[[Doc], None]) -> None:
    doc = load(kind)
    mutate(doc)
    with pytest.raises(DocumentError):
        validate(doc)


@pytest.mark.parametrize("document", [[], "x", None, {"schema": "other/1"}, {"schema": 1}])
def test_non_documents_are_rejected(document: object) -> None:
    with pytest.raises(DocumentError):
        validate(document)


def test_unknown_kind_is_rejected() -> None:
    with pytest.raises(DocumentError, match="unknown document kind"):
        validate({"schema": "canitrace.thing/1"})


def test_error_lists_every_problem() -> None:
    doc = load("run-manifest")
    del doc["harness"]
    doc["extra"] = 1
    with pytest.raises(DocumentError) as raised:
        validate(doc)
    assert len(raised.value.problems) == 2
