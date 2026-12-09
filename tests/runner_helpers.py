"""Helpers for the runner tests: a run spec, plan inputs and a fake docker CLI."""

import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from canitrace.runner.execute import DockerTimeout, Result
from canitrace.runner.plan import LABEL, Inputs, Package, RunSpec

RUN_ID = "0b7a3c1e-5d2f-4e6a-8b9c-1d2e3f4a5b6c"
IMAGE_ID = "sha256:" + "ab" * 32
PROBE_DIR = Path(__file__).parent / "sandbox" / "probe"
SWEEP_FILTER = f"--filter=label={LABEL}"


def make_spec(**overrides: Any) -> RunSpec:
    spec = RunSpec(
        run_id=RUN_ID,
        image="example-sdk:test",
        subject_id="example-sdk",
        subject_language="python",
        subject_package=Package("pypi", "example-sdk", "1.0.0"),
        runtime_name="python",
        runtime_version="3.14.10",
        scenario_id="chat.basic",
        scenario_version=1,
        layer_id="L0",
        lock_path=PROBE_DIR / "requirements.txt",
        lock_format="requirements-txt",
        layer_config={"OTEL_SERVICE_NAME": "example", "EXAMPLE_FLAG": True},
        timeout_seconds=30,
    )
    return replace(spec, **overrides)


def make_inputs(tmp_path: Path, **overrides: Any) -> Inputs:
    inputs = Inputs(
        subject_image_id=IMAGE_ID,
        mock_image="canitrace-mock:test",
        collector_image="otel/opentelemetry-collector-contrib:0@sha256:" + "cd" * 32,
        src_dir=tmp_path / "src",
        run_dir=tmp_path / "out" / RUN_ID,
        collector_config=tmp_path / "collector.yaml",
    )
    return replace(inputs, **overrides)


Handler = Callable[[Sequence[str]], Result]


class FakeDocker:
    """Records every argv and answers like the docker CLI would for a healthy run.

    ``overrides`` maps an argv prefix (as a tuple) to a handler; the longest match wins.
    """

    def __init__(self, overrides: dict[tuple[str, ...], Handler] | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.timeouts: list[float] = []
        self.overrides = overrides or {}

    def __call__(self, argv: Sequence[str], *, timeout: float) -> Result:
        self.calls.append(tuple(argv))
        self.timeouts.append(timeout)
        matches = [p for p in self.overrides if tuple(argv[: len(p)]) == p]
        if matches:
            return self.overrides[max(matches, key=len)](argv)
        return self.default(argv)

    def default(self, argv: Sequence[str]) -> Result:
        command = tuple(argv[1:3])
        if SWEEP_FILTER in argv:  # the sweep before a run finds nothing
            return Result(0, b"", b"")
        if command == ("image", "inspect"):
            info = [{"Id": IMAGE_ID, "Os": "linux", "Architecture": "amd64"}]
            return Result(0, json.dumps(info).encode(), b"")
        if argv[1] == "exec":
            ready = {"script_sha256": "x", "mock_version": "0.0.0", "url": "http://0.0.0.0:8080"}
            return Result(0, json.dumps(ready).encode(), b"")
        if argv[1] == "inspect":
            return Result(0, b"/mock running\n/collector running\n", b"")
        if argv[1] == "wait":
            return Result(0, b"0\n", b"")
        if argv[1] == "logs":
            return Result(0, b"subject out\n", b"subject err\n")
        if argv[1] == "diff":
            return Result(0, b"C /tmp\n", b"")
        if argv[1] == "ps":
            return Result(0, b"c1\nc2\nc3\n", b"")
        if command == ("network", "ls"):
            return Result(0, b"n1\n", b"")
        return Result(0, b"", b"")

    def commands(self) -> list[str]:
        """Each call shortened to its docker subcommand and, for some, its target."""
        return [" ".join(call[1:3]) if call[1] == "network" else call[1] for call in self.calls]


def fail(code: int = 1, stderr: bytes = b"boom") -> Handler:
    return lambda argv: Result(code, b"", stderr)


def times_out(then: Handler | None = None) -> Handler:
    """Time out on the first call, answer with ``then`` afterwards."""
    state = {"calls": 0}

    def handler(argv: Sequence[str]) -> Result:
        state["calls"] += 1
        if state["calls"] == 1 or then is None:
            raise DockerTimeout(" ".join(argv[:3]))
        return then(argv)

    return handler


def raises(error: BaseException) -> Handler:
    def handler(argv: Sequence[str]) -> Result:
        raise error

    return handler
