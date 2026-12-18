"""The docker CLI as one callable (ADR-0012), so tests can replace it with a fake.

The real one runs the ``docker`` CLI with an argument list (never a shell) in its own session, so
Ctrl-C reaches only this process and cleanup still runs.
"""

import contextlib
import shutil
import subprocess
import threading
from collections.abc import Generator, Sequence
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


STARTING_COMMANDS = frozenset({"build", "create", "exec", "pull", "run", "start"})
"""Docker commands that make or start something; a stopped ``StoppableDocker`` refuses them."""


def _starts_something(argv: Sequence[str]) -> bool:
    return (len(argv) > 1 and argv[1] in STARTING_COMMANDS) or tuple(argv[1:3]) == (
        "network",
        "create",
    )


class StoppableDocker:
    """``subprocess_docker`` for several threads at once, which one call can stop.

    Docker commands run in their own session, so Ctrl-C reaches only this process, and a signal
    only interrupts the main thread: commands that worker threads wait for keep running. ``stop``
    kills every command running now and refuses, from then on, every command that would make or
    start something (``build``, ``pull``, ``create``, ``start``, ``run``, ``exec``, ``network
    create``). Listing, inspecting, stopping and removing still work, so each run can clean up.
    """

    def __init__(self, executable: str | None = None) -> None:
        self._executable = executable
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen[bytes]] = set()
        self._stopped = False

    @property
    def stopped(self) -> bool:
        return self._stopped

    def __call__(self, argv: Sequence[str], *, timeout: float) -> Result:
        if not argv or argv[0] != "docker":
            raise ValueError("only docker commands are run")
        executable = self._executable or shutil.which("docker")
        if executable is None:
            raise RunnerError("the docker CLI is not on PATH")
        with self._lock:
            if self._stopped and _starts_something(argv):
                raise RunnerError(f"{' '.join(argv[:3])} refused: measuring was stopped")
            process = subprocess.Popen(  # noqa: S603 (an argument list built by the planner, no shell)
                [executable, *argv[1:]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            self._running.add(process)
        try:
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as error:
                process.kill()
                process.communicate()
                raise DockerTimeout(" ".join(argv[:3])) from error
        finally:
            with self._lock:
                self._running.discard(process)
        return Result(process.returncode, stdout, stderr)

    def stop(self) -> int:
        """Kill every running command and refuse new ones that start something. Returns how many
        commands were killed."""
        with self._lock:
            self._stopped = True
            running = list(self._running)
        for process in running:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        return len(running)


class KeyedLocks:
    """One lock per key, made when first asked for: ``with locks.hold(tag):`` lets one thread at
    a time build or pull the image ``tag``, while other tags go ahead."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    @contextlib.contextmanager
    def hold(self, key: str) -> Generator[None]:
        with self._lock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            yield


def ok(docker: Docker, argv: Sequence[str], timeout: float = COMMAND_SECONDS) -> Result:
    """Run ``argv``; a non-zero exit is a RunnerError."""
    result = docker(argv, timeout=timeout)
    if result.code != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RunnerError(f"{' '.join(argv[:3])} failed ({result.code}): {message}")
    return result
