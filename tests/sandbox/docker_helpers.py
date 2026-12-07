"""The docker CLI for the sandbox tests, and whether a daemon answers."""

import shutil
import subprocess
from functools import cache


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
