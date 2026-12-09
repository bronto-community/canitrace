"""The docker CLI as one callable (ADR-0012), so tests can replace it with a fake.

The real one runs the ``docker`` CLI with an argument list (never a shell) in its own session, so
Ctrl-C reaches only this process and cleanup still runs.
"""

import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

COMMAND_SECONDS = 120


class RunnerError(RuntimeError):
    """The sandbox could not be set up, run or cleaned up. No evidence index is written."""


@dataclass(frozen=True)
class Result:
    code: int
    stdout: bytes
    stderr: bytes


class DockerTimeout(Exception):
    """A docker command did not finish in time."""


class Docker(Protocol):
    def __call__(self, argv: Sequence[str], *, timeout: float) -> Result: ...


def subprocess_docker(argv: Sequence[str], *, timeout: float) -> Result:
    """Run one docker CLI command. Raises DockerTimeout if it takes longer than ``timeout``."""
    if not argv or argv[0] != "docker":
        raise ValueError("only docker commands are run")
    executable = shutil.which("docker")
    if executable is None:
        raise RunnerError("the docker CLI is not on PATH")
    try:
        done = subprocess.run(  # noqa: S603 (an argument list built by the planner, no shell)
            [executable, *argv[1:]],
            capture_output=True,
            timeout=timeout,
            check=False,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired as error:
        raise DockerTimeout(" ".join(argv[:3])) from error
    return Result(done.returncode, done.stdout, done.stderr)


def ok(docker: Docker, argv: Sequence[str], timeout: float = COMMAND_SECONDS) -> Result:
    """Run ``argv``; a non-zero exit is a RunnerError."""
    result = docker(argv, timeout=timeout)
    if result.code != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RunnerError(f"{' '.join(argv[:3])} failed ({result.code}): {message}")
    return result
