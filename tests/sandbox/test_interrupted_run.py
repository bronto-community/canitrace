"""A run killed mid-way leaves nothing behind (ADR-0012, "Leftovers"), against a real daemon.

The runner runs as a child process with a sleeping probe subject. SIGTERM must make it remove its
own sandbox; after SIGKILL, the sweep (limited to this test's run id, as the daemon may be shared
with other runs) must find the run gone and remove it. The tests only ever touch resources
labelled with their own run ids.
"""

import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest

from canitrace.runner.plan import LABEL, pinned_images
from tests.sandbox.docker_helpers import docker

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = Path(__file__).parent / "probe"
TEST_LABEL = "canitrace.test=interrupted-run"
START_SECONDS = 600  # the first run may build the mock image
EXIT_SECONDS = 120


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


def leftovers(run_id: str) -> tuple[list[str], list[str]]:
    label = f"--filter=label={LABEL}={run_id}"
    containers = docker("ps", "--all", "--quiet", label).stdout.decode().split()
    networks = docker("network", "ls", "--quiet", label).stdout.decode().split()
    return containers, networks


@pytest.fixture
def run_id() -> Generator[str]:
    """A fresh run id; whatever carries it is removed afterwards, and nothing else."""
    run_id = str(uuid.uuid4())
    yield run_id
    containers, networks = leftovers(run_id)
    if containers:
        docker("rm", "--force", "--volumes", *containers)
    for network in networks:
        docker("network", "rm", network)


def start_runner(image: str, run_id: str, out: Path) -> subprocess.Popen[bytes]:
    runtime = pinned_images()["python"].tag.removesuffix("-slim")
    argv = [
        *("--image", image, "--subject-id=sandbox-probe", "--language=python"),
        *("--package", "canitrace", "sandbox-probe", "1"),
        *("--runtime", "python", runtime),
        *("--scenario=chat.basic", "--scenario-version=1", "--layer=L0"),
        *("--lock", str(PROBE_DIR / "requirements.txt"), "--lock-format=requirements-txt"),
        *("--config=PROBE_SLEEP_SECONDS=600", "--timeout=900"),
        *(f"--run-id={run_id}", f"--out={out}"),
    ]
    return subprocess.Popen(  # noqa: S603 (a fixed argument list)
        [sys.executable, "-m", "canitrace.runner", *argv],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,  # signals from the test session do not reach it
    )


def wait_for_subject(runner: subprocess.Popen[bytes], run_id: str) -> None:
    """Until the subject container runs, i.e. the whole sandbox is up."""
    name = f"canitrace-{run_id}-subject"
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if runner.poll() is not None:
            _, err = runner.communicate()
            pytest.fail(f"the runner exited early ({runner.returncode}): {err.decode()[-2000:]}")
        state = docker("inspect", "--format={{.State.Status}}", name, timeout=30)
        if state.returncode == 0 and state.stdout.decode().strip() == "running":
            return
        time.sleep(0.5)
    runner.kill()
    pytest.fail("the sandbox did not come up in time")


def test_sigterm_removes_the_sandbox(probe_image: str, run_id: str, tmp_path: Path) -> None:
    runner = start_runner(probe_image, run_id, tmp_path)
    wait_for_subject(runner, run_id)
    containers, networks = leftovers(run_id)
    assert (len(containers), len(networks)) == (3, 1)
    os.kill(runner.pid, signal.SIGTERM)
    _, err = runner.communicate(timeout=EXIT_SECONDS)
    assert runner.returncode == 130, err.decode()
    assert "interrupted; sandbox removed" in err.decode()
    assert leftovers(run_id) == ([], [])


def test_sweep_removes_the_sandbox_of_a_killed_run(
    probe_image: str, run_id: str, tmp_path: Path
) -> None:
    runner = start_runner(probe_image, run_id, tmp_path)
    wait_for_subject(runner, run_id)
    runner.kill()  # SIGKILL: no chance to clean up
    runner.communicate(timeout=EXIT_SECONDS)
    containers, networks = leftovers(run_id)
    assert (len(containers), len(networks)) == (3, 1)

    cleanup = [sys.executable, "-m", "canitrace.runner", "cleanup", f"--run-id={run_id}"]
    dry = subprocess.run(  # noqa: S603 (a fixed argument list)
        [*cleanup, "--dry-run"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False
    )
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.startswith(f"would remove run {run_id}: owner process {runner.pid} is gone")
    assert leftovers(run_id) == (containers, networks)

    done = subprocess.run(  # noqa: S603 (a fixed argument list)
        cleanup, cwd=ROOT, capture_output=True, text=True, timeout=300, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(f"removed run {run_id}")
    assert leftovers(run_id) == ([], [])
