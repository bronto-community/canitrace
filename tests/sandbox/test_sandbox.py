"""The sandbox, for real: the probe subject runs through the runner in Docker (ADR-0012).

Skipped when no Docker daemon answers, unless CANITRACE_REQUIRE_DOCKER=1 (as in CI), which
turns a missing daemon into a failure.
"""

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Generator
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from canitrace.documents import digest, validate
from canitrace.otlp import read_spans
from canitrace.rubric import load_scenario
from canitrace.runner.execute import Outcome, run
from canitrace.runner.plan import DUMMY_API_KEY, LABEL, Package, RunSpec, pinned_images

pytestmark = pytest.mark.docker

PROBE_DIR = Path(__file__).parent / "probe"
TEST_LABEL = "canitrace.test=sandbox"


def docker(*args: str, timeout: float = 600) -> subprocess.CompletedProcess[bytes]:
    executable = shutil.which("docker")
    assert executable is not None
    return subprocess.run(  # noqa: S603 (fixed argument lists)
        [executable, *args], capture_output=True, timeout=timeout, check=False
    )


@cache
def docker_problem() -> str | None:
    if shutil.which("docker") is None:
        return "the docker CLI is not installed"
    try:
        info = docker("info", "--format={{.ServerVersion}}", timeout=30)
    except subprocess.TimeoutExpired:
        return "docker info timed out"
    if info.returncode != 0:
        return "no Docker daemon: " + info.stderr.decode("utf-8", "replace").strip()[:200]
    return None


@pytest.fixture(scope="module", autouse=True)
def requires_docker() -> None:
    problem = docker_problem()
    if problem is None:
        return
    if os.environ.get("CANITRACE_REQUIRE_DOCKER") == "1":
        pytest.fail(problem)
    pytest.skip(problem)


@pytest.fixture(scope="module")
def probe_image() -> Generator[str]:
    tag = f"canitrace-sandbox-probe:{uuid.uuid4().hex[:12]}"
    built = docker(
        "build",
        "--quiet",
        "--load",
        f"--label={TEST_LABEL}",
        f"--build-arg=PYTHON_IMAGE={pinned_images()['python'].reference}",
        f"--tag={tag}",
        str(PROBE_DIR),
    )
    assert built.returncode == 0, built.stderr.decode()
    yield tag
    docker("image", "rm", "--force", tag)


def spec(image: str, **overrides: Any) -> RunSpec:
    values: dict[str, Any] = {
        "run_id": str(uuid.uuid4()),
        "image": image,
        "subject_id": "sandbox-probe",
        "subject_language": "python",
        "subject_package": Package("canitrace", "sandbox-probe", "1"),
        "runtime_name": "python",
        "runtime_version": pinned_images()["python"].tag.removesuffix("-slim"),
        "scenario_id": "chat.basic",
        "scenario_version": 1,
        "layer_id": "L0",
        "lock_path": PROBE_DIR / "requirements.txt",
        "lock_format": "requirements-txt",
        "timeout_seconds": 120,
    }
    values.update(overrides)
    return RunSpec(**values)


def leftovers(run_id: str) -> tuple[list[str], list[str]]:
    label = f"--filter=label={LABEL}={run_id}"
    containers = docker("ps", "--all", "--quiet", label).stdout.decode().split()
    networks = docker("network", "ls", "--quiet", label).stdout.decode().split()
    return containers, networks


def check_documents(outcome: Outcome) -> dict[str, dict[str, Any]]:
    manifest = json.loads((outcome.run_dir / "manifest.json").read_bytes())
    index = json.loads((outcome.run_dir / "evidence-index.json").read_bytes())
    assert validate(manifest) == "run-manifest"
    assert validate(index) == "evidence-index"
    assert index["manifest_sha256"] == digest(manifest)
    return {a["path"]: a for a in index["artifacts"]}


@pytest.fixture(scope="module")
def probe_run(probe_image: str, tmp_path_factory: pytest.TempPathFactory) -> Outcome:
    return run(spec(probe_image), tmp_path_factory.mktemp("runs"))


@pytest.mark.parametrize(
    "check",
    [
        "non_root",
        "no_capabilities",
        "no_new_privileges",
        "seccomp_filtered",
        "root_read_only",
        "tmp_writable",
        "tmp_not_executable",
        "no_egress",
        "no_public_dns",
        "no_docker_socket",
        "mock_chat",
        "otlp_span",
    ],
)
def test_probe_check(probe_run: Outcome, check: str) -> None:
    report = json.loads(probe_run.execution.stdout)
    assert report["checks"][check]["ok"], report["checks"][check]["detail"]


def test_probe_run_completed(probe_run: Outcome, probe_image: str) -> None:
    assert probe_run.execution.exit_code == 0
    assert not probe_run.execution.timed_out
    assert probe_run.execution.stderr == b"probe done\n"
    image_id = docker("image", "inspect", "--format={{.Id}}", probe_image).stdout.decode().strip()
    assert probe_run.manifest["environment"]["image_digest"] == image_id


def test_probe_got_the_scripted_reply(probe_run: Outcome) -> None:
    truth = load_scenario("chat.basic", 1)["truth"]
    chat = json.loads(probe_run.execution.stdout)["chat"]
    assert chat["id"] == truth["response_id"]
    assert chat["model"] == truth["response_model"]
    assert chat["usage"]["prompt_tokens"] == truth["input_tokens"]
    assert chat["usage"]["completion_tokens"] == truth["output_tokens"]


def test_mock_journal_has_the_one_expected_call(probe_run: Outcome) -> None:
    raw = (probe_run.run_dir / "mock-journal.jsonl").read_bytes()
    entries = [json.loads(line) for line in raw.splitlines()]
    assert len(entries) == 1
    assert entries[0]["expected"] is True
    assert entries[0]["violation"] is None
    assert entries[0]["response"]["status"] == 200
    assert entries[0]["request"]["user_agent"] == "canitrace-sandbox-probe"
    assert DUMMY_API_KEY.encode() not in raw


def test_probe_span_reached_the_collector(probe_run: Outcome) -> None:
    spans = read_spans((probe_run.run_dir / "otlp-traces.jsonl").read_bytes())
    assert [s.name for s in spans] == ["probe-span"]
    assert spans[0].attributes == {"probe.ok": True}


def test_evidence_is_indexed(probe_run: Outcome) -> None:
    artifacts = check_documents(probe_run)
    assert artifacts["otlp-traces.jsonl"]["size_bytes"] > 0
    # Nothing emitted is evidence too: the empty files are listed.
    assert artifacts["otlp-metrics.jsonl"]["size_bytes"] == 0
    assert artifacts["otlp-logs.jsonl"]["size_bytes"] == 0
    assert {a["kind"] for a in artifacts.values()} >= {"mock-journal", "stdout", "lockfile"}


def test_nothing_is_left_behind(probe_run: Outcome) -> None:
    assert leftovers(probe_run.manifest["run_id"]) == ([], [])


def test_timeout_kills_the_subject(probe_image: str, tmp_path: Path) -> None:
    sleeper = spec(probe_image, layer_config={"PROBE_SLEEP_SECONDS": 600}, timeout_seconds=3)
    outcome = run(sleeper, tmp_path)
    assert outcome.execution.timed_out
    assert outcome.execution.exit_code != 0
    assert outcome.index["exit"] == {"code": outcome.execution.exit_code, "timed_out": True}
    assert outcome.execution.stdout == b"sleeping\n"
    check_documents(outcome)
    assert leftovers(sleeper.run_id) == ([], [])
