"""Result trees for the results and site tests, built from the committed results."""

import copy
import shutil
from pathlib import Path
from typing import Any

from canitrace.documents import canonical_json, digest, validate
from canitrace.results import (
    INDEX_FILE,
    MANIFEST_FILE,
    REPEATS_DIR,
    RESULT_FILE,
    Entry,
    entry_path,
    load_entry,
)

Doc = dict[str, Any]
REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "results"
# Untrusted text as a subject could make the scorer or the runner record it.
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
    hostile layer setting, next to nothing else."""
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
    _check(result, "span.single")["capability"] = {
        "outcome": "flaky",
        "per_repeat": ["pass", "fail", "pass"],
    }
    _check(result, "usage.input_tokens")["conformance"] = {"outcome": "missing"}
    manifests: list[Doc] = []
    for manifest in template.manifests:
        changed = copy.deepcopy(manifest)
        changed["subject"]["id"] = "example-sdk"
        changed["subject"]["package"]["name"] = "example"
        changed["layer"]["id"] = "L2"
        changed["layer"]["config"] = {"EXAMPLE_SETTING": HOSTILE}
        manifests.append(changed)
    write_entry(root, result, manifests, list(template.indexes))
    return root
