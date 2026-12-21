"""Result trees for the results and site tests, built from the committed results."""

import copy
import json
import shutil
import tomllib
from functools import cache
from pathlib import Path
from typing import Any

from canitrace.catalogue import CATALOGUE_DIR, SUBJECT_FILE
from canitrace.documents import canonical_json, digest, validate
from canitrace.results import (
    INDEX_FILE,
    MANIFEST_FILE,
    REPEATS_DIR,
    RESULT_FILE,
    Entry,
    entry_path,
    load_entry,
    load_results,
)
from tests.catalogue_helpers import toml_value

Doc = dict[str, Any]
REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "results"
# Untrusted text as a subject could make the scorer or the runner record it.


@cache
def loaded_results(root: Path) -> tuple[Entry, ...]:
    """``load_results(root)``, read once per process. Loading validates and hashes every
    document, which takes minutes for the committed results, so tests that only read a tree
    that nothing changes during the run share one load. Never mutate what it returns."""
    return tuple(load_results(root))


HOSTILE = "<script>alert(\"x\")</script> & 'q' <b>"
HOSTILE_ESCAPED = "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#x27;q&#x27; &lt;b&gt;"


def committed(subject: str, layer: str, scenario: str) -> Entry:
    return load_entry(RESULTS / subject / layer / scenario, RESULTS)


def copy_results(to: Path) -> Path:
    shutil.copytree(RESULTS, to)
    return to


def write_entry(root: Path, result: Doc, manifests: list[Doc], indexes: list[Doc]) -> Path:
    """Write an entry whose digests fit together: each index names its manifest, and the
    result names each index as its evidence."""
    result = copy.deepcopy(result)
    manifests = copy.deepcopy(manifests)
    indexes = copy.deepcopy(indexes)
    for number, (manifest, index) in enumerate(zip(manifests, indexes, strict=True)):
        manifest["repeat"] = {"index": number, "of": len(manifests)}
        index["manifest_sha256"] = digest(manifest)
    result["inputs"]["evidence"] = [digest(index) for index in indexes]
    directory = entry_path(root, result)
    if directory.exists():
        shutil.rmtree(directory)
    for number, (manifest, index) in enumerate(zip(manifests, indexes, strict=True)):
        repeat = directory / REPEATS_DIR / str(number)
        repeat.mkdir(parents=True)
        (repeat / MANIFEST_FILE).write_bytes(canonical_json(validate_doc(manifest)))
        (repeat / INDEX_FILE).write_bytes(canonical_json(validate_doc(index)))
    (directory / RESULT_FILE).write_bytes(canonical_json(validate_doc(result)))
    return directory


def validate_doc(document: Doc) -> Doc:
    validate(document)
    return document


def _check(result: Doc, check_id: str) -> Doc:
    return next(c for c in result["checks"] if c["id"] == check_id)


def showcase(root: Path) -> Path:
    """One made-up subject at L2 whose results show every outcome, with hostile notes and a
    hostile layer setting, next to nothing else. Its catalogue is ``showcase_catalogue``."""
    template = committed("openai-python", "L3", "chat.basic.v1")
    result = copy.deepcopy(template.result)
    result["subject"]["id"] = "example-sdk"
    result["layer"] = "L2"
    _check(result, "call.finish_reasons")["capability"] = {"outcome": "fail", "observed": HOSTILE}
    _check(result, "call.finish_reasons")["conformance"] = {"outcome": "fail", "observed": HOSTILE}
    _check(result, "call.response_id")["capability"] = {"outcome": "not_applicable"}
    _check(result, "call.response_id")["conformance"] = {"outcome": "not_applicable"}
    _check(result, "metric.token_usage")["capability"] = {
        "outcome": "error",
        "observed": "metrics unreadable",
    }
    _check(result, "metric.token_usage")["conformance"] = {"outcome": "error"}
    _check(result, "dup.call_span")["capability"] = {
        "outcome": "flaky",
        "per_repeat": ["pass", "fail", "pass"],
    }
    _check(result, "usage.input_tokens")["conformance"] = {"outcome": "missing"}
    manifests: list[Doc] = []
    for manifest in template.manifests:
        changed = copy.deepcopy(manifest)
        changed["subject"]["id"] = "example-sdk"
        changed["layer"]["id"] = "L2"
        changed["layer"]["config"] = {"EXAMPLE_SETTING": HOSTILE}
        changed["layer"]["start"] = "opentelemetry-instrument python {entrypoint}"
        changed["layer"].pop("files", None)
        manifests.append(changed)
    write_entry(root, result, manifests, list(template.indexes))
    return root


def showcase_catalogue(root: Path) -> Path:
    """A catalogue holding the showcase's subject: openai-python's files, its L3 as layer L2
    with the hostile setting, and a hostile family title."""
    source = CATALOGUE_DIR / "openai-python"
    directory = root / "example-sdk"
    shutil.copytree(source, directory)
    document = tomllib.loads((source / SUBJECT_FILE).read_text("utf-8"))
    layer = document["layers"]["L3"] | {"config": {"EXAMPLE_SETTING": HOSTILE}}
    document |= {
        "id": "example-sdk",
        "family": {"id": "example", "title": HOSTILE, "kind": "framework"},
        "layers": {"L2": layer},
    }
    text = "\n".join(f"{json.dumps(k)} = {toml_value(v)}" for k, v in document.items())
    (directory / SUBJECT_FILE).write_text(text + "\n", "utf-8")
    return root
