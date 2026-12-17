"""The committed results tree (ADR-0014): what it holds and what loading refuses."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json
from canitrace.results import (
    INDEX_FILE,
    MANIFEST_FILE,
    REPEATS_DIR,
    RESULT_FILE,
    ResultsError,
    add_measurement,
    load_entry,
    load_results,
)
from canitrace.results import __main__ as cli
from tests.known_flaky import mask
from tests.results_helpers import REPO, RESULTS, committed, copy_results, write_entry

GOLDEN = REPO / "tests" / "fixtures" / "golden" / "measure"


def test_committed_results_agree_with_the_golden_outcomes() -> None:
    """The committed results and the table the docker tests check can't drift apart."""
    entries = load_results(RESULTS)
    by_subject: dict[str, dict[str, dict[str, dict[str, list[str | None]]]]] = {}
    for entry in entries:
        scenario_id, _ = entry.scenario
        by_subject.setdefault(entry.subject_id, {}).setdefault(entry.layer, {})[scenario_id] = {
            c["id"]: [
                c["capability"]["outcome"],
                c["conformance"]["outcome"] if c["conformance"] else None,
            ]
            for c in entry.result["checks"]
        }
    goldens = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in GOLDEN.glob("*.json")}
    assert _masked(by_subject) == _masked(goldens)


def _masked(tables: dict[str, Any]) -> dict[str, Any]:
    return {
        subject: {
            layer: {s: mask(subject, layer, s, outcomes) for s, outcomes in scenarios.items()}
            for layer, scenarios in layers.items()
        }
        for subject, layers in tables.items()
    }


def test_committed_results_name_their_inputs() -> None:
    for entry in load_results(RESULTS):
        assert entry.result["inputs"]["rubric"] == "2"
        assert entry.result["inputs"]["semconv"] == "genai-0.1.0"
        assert len(entry.manifests) == len(entry.result["inputs"]["evidence"]) >= 2
        assert all(not m["harness"]["dirty"] for m in entry.manifests)


def test_committed_results_measured_the_declared_setup() -> None:
    """ADR-0029: every result was measured with its layer's start command and bootstrap file as
    the catalogue declares them now. Changing either without measuring again fails here."""
    for entry in load_results(RESULTS):
        layer = load_subject(entry.result["subject"]["id"]).layer(entry.result["layer"])
        declared = {"start": layer.start, "files": [f.document() for f in layer.files]}
        for manifest in entry.manifests:
            measured = manifest["layer"]
            where = f"{entry.directory}: measure again"
            assert measured.get("start") == declared["start"], where
            assert measured.get("files", []) == declared["files"], where


def _entry_dir(root: Path) -> Path:
    return root / "openai-python" / "L3" / "chat.basic.v1"


def test_a_reformatted_document_is_refused(tmp_path: Path) -> None:
    root = copy_results(tmp_path / "results")
    path = _entry_dir(root) / RESULT_FILE
    path.write_text(json.dumps(json.loads(path.read_bytes()), indent=2), encoding="utf-8")
    with pytest.raises(ResultsError, match="canonical form"):
        load_results(root)


def test_a_result_naming_other_evidence_is_refused(tmp_path: Path) -> None:
    root = copy_results(tmp_path / "results")
    entry = load_entry(_entry_dir(root), root)
    result = json.loads(json.dumps(entry.result))
    result["inputs"]["evidence"][0] = "0" * 64
    (_entry_dir(root) / RESULT_FILE).write_bytes(canonical_json(result))
    with pytest.raises(ResultsError, match="not the result's evidence 0"):
        load_results(root)


def test_an_index_naming_another_manifest_is_refused(tmp_path: Path) -> None:
    root = copy_results(tmp_path / "results")
    repeat = _entry_dir(root) / REPEATS_DIR
    shutil.copyfile(repeat / "1" / MANIFEST_FILE, repeat / "0" / MANIFEST_FILE)
    with pytest.raises(ResultsError, match="names another manifest"):
        load_results(root)


def test_a_dirty_measurement_is_refused(tmp_path: Path) -> None:
    template = committed("openai-python", "L3", "chat.basic.v1")
    manifests = [json.loads(json.dumps(m)) for m in template.manifests]
    for manifest in manifests:
        manifest["harness"]["dirty"] = True
    root = tmp_path / "results"
    write_entry(root, template.result, manifests, list(template.indexes))
    with pytest.raises(ResultsError, match="uncommitted changes"):
        load_results(root)


def test_manifests_of_another_layer_are_refused(tmp_path: Path) -> None:
    template = committed("openai-python", "L3", "chat.basic.v1")
    manifests = [json.loads(json.dumps(m)) for m in template.manifests]
    manifests[1]["layer"]["id"] = "L2"
    root = tmp_path / "results"
    write_entry(root, template.result, manifests, list(template.indexes))
    with pytest.raises(ResultsError, match="another subject, layer or scenario"):
        load_results(root)


def test_an_entry_in_the_wrong_place_is_refused(tmp_path: Path) -> None:
    root = copy_results(tmp_path / "results")
    _entry_dir(root).rename(root / "openai-python" / "L0" / "chat.basic.v2")
    with pytest.raises(ResultsError, match="expected at"):
        load_results(root)


@pytest.mark.parametrize(
    "stray", ["openai-python/notes.txt", "openai-python/L3/chat.basic.v1/repeats/0/stdout.txt"]
)
def test_stray_files_are_refused(tmp_path: Path, stray: str) -> None:
    root = copy_results(tmp_path / "results")
    (root / stray).write_text("evidence does not belong here\n", encoding="utf-8")
    with pytest.raises(ResultsError):
        load_results(root)


def test_a_missing_repeat_is_refused(tmp_path: Path) -> None:
    root = copy_results(tmp_path / "results")
    shutil.rmtree(_entry_dir(root) / REPEATS_DIR / "2")
    with pytest.raises(ResultsError, match="missing"):
        load_results(root)


# --- adding a measurement -----------------------------------------------------------------


def _measurement(tmp_path: Path, scenario: str = "chat.basic.v1") -> Path:
    """A measurement directory as canitrace.measure writes it, minus the raw evidence."""
    entry = committed("openai-python", "L3", scenario)
    directory = tmp_path / "measurements" / "openai-python" / "L3" / scenario
    directory.mkdir(parents=True)
    shutil.copyfile(entry.directory / RESULT_FILE, directory / RESULT_FILE)
    for number, manifest in enumerate(entry.manifests):
        run = directory / manifest["run_id"]
        run.mkdir()
        for name in (MANIFEST_FILE, INDEX_FILE):
            shutil.copyfile(entry.directory / REPEATS_DIR / str(number) / name, run / name)
        (run / "otlp-traces.jsonl").write_bytes(b"{}\n")
    return directory


def test_a_measurement_is_copied_byte_for_byte(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    root = tmp_path / "results"
    entry = add_measurement(measurement, root)
    original = _entry_dir(RESULTS)
    copied = sorted(p.relative_to(entry.directory) for p in entry.directory.rglob("*.json"))
    assert copied == sorted(p.relative_to(original) for p in original.rglob("*.json"))
    for relative in copied:
        assert (entry.directory / relative).read_bytes() == (original / relative).read_bytes()
    assert not list(root.rglob("*.jsonl")), "raw evidence is never copied"
    assert [e.directory for e in load_results(root)] == [entry.directory]


def test_an_existing_entry_is_kept_unless_replaced(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    root = tmp_path / "results"
    add_measurement(measurement, root)
    with pytest.raises(ResultsError, match="already exists"):
        add_measurement(measurement, root)
    add_measurement(measurement, root, replace=True)
    assert len(load_results(root)) == 1


def test_a_refused_replacement_keeps_the_existing_entry(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    root = tmp_path / "results"
    entry = add_measurement(measurement, root)
    kept = {p: p.read_bytes() for p in entry.directory.rglob("*.json")}
    run = next(p for p in measurement.iterdir() if p.is_dir())
    (run / MANIFEST_FILE).write_bytes((run / MANIFEST_FILE).read_bytes() + b"\n")
    with pytest.raises(ResultsError, match="not in canonical form"):
        add_measurement(measurement, root, replace=True)
    assert {p: p.read_bytes() for p in entry.directory.rglob("*.json")} == kept
    assert not list(root.rglob("*.partial"))


def test_a_measurement_with_a_missing_run_is_refused(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    shutil.rmtree(next(p for p in measurement.iterdir() if p.is_dir()))
    with pytest.raises(ResultsError, match="runs of repeats"):
        add_measurement(measurement, tmp_path / "results")
    assert not (tmp_path / "results").exists()


def test_cli_adds_and_checks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "results"
    # These measurements carry no raw evidence, so they are added without packing it
    # (tests/test_evidence.py adds a measurement with its evidence).
    add = ["--to", str(root), "--without-evidence"]
    assert cli.main(["add", str(_measurement(tmp_path)), *add]) == 0
    assert cli.main(["check", "--results", str(root)]) == 0
    assert capsys.readouterr().out.strip().endswith("1 results")
    assert cli.main(["add", str(_measurement(tmp_path / "again")), *add]) == 1
    assert "already exists" in capsys.readouterr().err


def test_cli_refuses_a_measurement_whose_evidence_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "results"
    store = tmp_path / "store"
    measurement = str(_measurement(tmp_path))
    assert cli.main(["add", measurement, "--to", str(root), "--evidence-store", str(store)]) == 1
    assert "No such file" in capsys.readouterr().err
    assert not root.exists()
    assert not store.exists()
