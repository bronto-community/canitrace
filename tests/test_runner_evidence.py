import hashlib
import tomllib
from pathlib import Path
from typing import cast

import pytest

from canitrace.documents import DocumentError, digest, load_schema, validate
from canitrace.runner import evidence
from canitrace.runner.evidence import Entry, Harness, SubjectImage
from canitrace.runner.plan import Package, SetupFile
from tests.runner_helpers import IMAGE_ID, make_spec

ROOT = Path(__file__).parent.parent
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def manifest(**overrides: object) -> dict[str, object]:
    return evidence.build_manifest(
        make_spec(**overrides),
        created_at="2026-12-07T09:00:00Z",
        harness=Harness("0.0.0", "a" * 40, dirty=False),
        image=SubjectImage(IMAGE_ID, "linux", "amd64"),
        mock_version="0.0.0",
        script_sha256="b" * 64,
        lock_sha256="c" * 64,
    )


def test_manifest_is_valid_and_carries_the_image_digest() -> None:
    doc = manifest()
    assert validate(doc) == "run-manifest"
    assert doc["environment"] == {
        "image_digest": IMAGE_ID,
        "runtime": {"name": "python", "version": "3.14.10"},
        "os": "linux",
        "arch": "amd64",
    }
    assert doc["layer"] == {
        "id": "L0",
        "packages": [],
        "config": {"EXAMPLE_FLAG": True, "OTEL_SERVICE_NAME": "example"},
    }


def test_manifest_records_the_declared_setup() -> None:
    """ADR-0029: the start command as declared and the bootstrap file by path and digest."""
    bootstrap = SetupFile("subjects/_shared/python/telemetry.py", "d" * 64)
    doc = manifest(layer_start="python {entrypoint}", layer_files=(bootstrap,))
    assert doc["layer"] == {
        "id": "L0",
        "packages": [],
        "config": {"EXAMPLE_FLAG": True, "OTEL_SERVICE_NAME": "example"},
        "start": "python {entrypoint}",
        "files": [{"path": "subjects/_shared/python/telemetry.py", "sha256": "d" * 64}],
    }
    zero_code = manifest(layer_start="opentelemetry-instrument python {entrypoint}")
    assert "files" not in cast(dict[str, object], zero_code["layer"])


def test_manifest_rules_apply() -> None:
    with pytest.raises(DocumentError, match="native layers"):
        manifest(layer_packages=(Package("pypi", "example-instrumentation", "1.0"),))
    with pytest.raises(DocumentError, match="index must be below"):
        manifest(repeat_index=1, repeat_of=1)


def test_run_entries_use_every_captured_kind() -> None:
    kinds = {entry.kind for entry in evidence.run_entries("uv.lock", sidecar=True)}
    schema_kinds = set(
        load_schema("evidence-index", 1)["properties"]["artifacts"]["items"]["properties"]["kind"][
            "enum"
        ]
    )
    # Egress and DNS logs are not captured yet (ADR-0012).
    assert kinds == schema_kinds - {"egress-log", "dns-log"}
    # Only a run with the OBI sidecar has its log (ADR-0021).
    assert kinds - {e.kind for e in evidence.run_entries("uv.lock")} == {"sidecar-log"}


def write_run(run_dir: Path) -> list[Entry]:
    entries = evidence.run_entries("requirements.txt")
    (run_dir / "lock").mkdir(parents=True)
    for entry in entries:
        (run_dir / entry.path).write_bytes(b"")
    (run_dir / "otlp-traces.jsonl").write_bytes(b'{"resourceSpans":[]}\n')
    (run_dir / "stdout.txt").write_bytes(b"hello\n")
    return entries


def test_index_is_sorted_with_digests_and_lists_empty_files(tmp_path: Path) -> None:
    entries = write_run(tmp_path)
    doc = manifest()
    index = evidence.build_index(
        tmp_path,
        list(reversed(entries)),
        manifest=doc,
        started_at="2026-12-07T09:00:01Z",
        finished_at="2026-12-07T09:00:09Z",
        exit_code=0,
        timed_out=False,
    )
    assert validate(index) == "evidence-index"
    assert index["manifest_sha256"] == digest(doc)
    paths = [a["path"] for a in index["artifacts"]]
    assert paths == sorted(paths)
    assert len(paths) == len(entries)
    by_path = {a["path"]: a for a in index["artifacts"]}
    traces = by_path["otlp-traces.jsonl"]
    assert traces["size_bytes"] == 21
    assert traces["sha256"] == hashlib.sha256(b'{"resourceSpans":[]}\n').hexdigest()
    assert traces["kind"] == "otlp-traces"
    assert traces["media_type"] == "application/x-ndjson"
    assert by_path["otlp-metrics.jsonl"]["size_bytes"] == 0
    assert by_path["otlp-metrics.jsonl"]["sha256"] == EMPTY_SHA256
    assert by_path["lock/requirements.txt"]["kind"] == "lockfile"


def test_index_refuses_duplicate_paths_and_missing_files(tmp_path: Path) -> None:
    entries = write_run(tmp_path)
    doc = manifest()

    def index(listed: list[Entry]) -> object:
        return evidence.build_index(
            tmp_path,
            listed,
            manifest=doc,
            started_at="2026-12-07T09:00:01Z",
            finished_at="2026-12-07T09:00:09Z",
            exit_code=0,
            timed_out=False,
        )

    with pytest.raises(DocumentError, match="unique"):
        index([*entries, entries[0]])
    (tmp_path / "stderr.txt").unlink()
    with pytest.raises(FileNotFoundError):
        index(entries)


def test_documents_are_written_canonically_once(tmp_path: Path) -> None:
    doc = manifest()
    path = tmp_path / "manifest.json"
    evidence.write_document(path, doc)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest(doc)
    with pytest.raises(FileExistsError):
        evidence.write_document(path, doc)


def test_mock_image_requirements_match_the_lock() -> None:
    """The mock image installs exactly canitrace's locked runtime dependencies."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    packages = {p["name"]: p for p in lock["package"]}

    def closure(name: str, seen: set[str]) -> set[str]:
        for dependency in packages[name].get("dependencies", []):
            if dependency["name"] not in seen:
                seen.add(dependency["name"])
                closure(dependency["name"], seen)
        return seen

    runtime = closure("canitrace", set())
    text = (ROOT / "src/canitrace/runner/mock_image/requirements.txt").read_text("utf-8")
    pinned: dict[str, str] = {}
    hashes: dict[str, set[str]] = {}
    current = ""
    for line in text.splitlines():
        stripped = line.strip().rstrip("\\").strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("--hash="):
            hashes[current].add(stripped.removeprefix("--hash="))
        else:
            current, _, version = stripped.partition("==")
            pinned[current] = version
            hashes[current] = set()
    assert set(pinned) == runtime, "regenerate requirements.txt (see its header)"
    for name, version in pinned.items():
        package = packages[name]
        assert version == package["version"], f"{name}: regenerate requirements.txt"
        locked = {w["hash"] for w in package.get("wheels", [])} | {package["sdist"]["hash"]}
        assert hashes[name], name
        assert hashes[name] <= locked, name


def test_dockerfiles_take_the_pinned_python_image() -> None:
    for dockerfile in (
        ROOT / "src/canitrace/runner/mock_image/Dockerfile",
        ROOT / "tests/sandbox/probe/Dockerfile",
    ):
        froms = [line for line in dockerfile.read_text().splitlines() if line.startswith("FROM")]
        assert froms == ["FROM ${PYTHON_IMAGE}"], dockerfile
