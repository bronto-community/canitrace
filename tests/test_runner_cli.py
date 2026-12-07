import json
import signal
from pathlib import Path

import pytest

from canitrace.runner import __main__ as cli
from canitrace.runner.execute import Execution, Outcome, RunnerError
from canitrace.runner.plan import Package, RunSpec

ARGS = [
    "--image=example-sdk:test",
    "--subject-id=example-sdk",
    "--language=python",
    "--package",
    "pypi",
    "example-sdk",
    "1.0.0",
    "--runtime",
    "python",
    "3.14.10",
    "--scenario=chat.basic",
    "--scenario-version=1",
    "--layer=L3",
    "--layer-package",
    "pypi",
    "example-instrumentation",
    "0.1",
    "--config=OTEL_SERVICE_NAME=example",
    "--lock=uv.lock",
    "--lock-format=uv",
    "--run-id=0b7a3c1e-5d2f-4e6a-8b9c-1d2e3f4a5b6c",
]


def test_cli_builds_the_spec_and_prints_a_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[RunSpec] = []

    def fake_run(spec: RunSpec, out: Path) -> Outcome:
        seen.append(spec)
        index = {"artifacts": [1, 2]}
        return Outcome(out / spec.run_id, {}, index, Execution(3, False, b"", b"", b""))

    handlers = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main(ARGS) == 0
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == handlers
    (spec,) = seen
    assert spec.layer_packages == (Package("pypi", "example-instrumentation", "0.1"),)
    assert spec.layer_config == {"OTEL_SERVICE_NAME": "example"}
    assert spec.runtime_version == "3.14.10"
    summary = json.loads(capsys.readouterr().out)
    assert summary == {
        "artifacts": 2,
        "exit_code": 3,
        "run_dir": str(Path("runs") / spec.run_id),
        "timed_out": False,
    }


def test_cli_reports_runner_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run(spec: RunSpec, out: Path) -> Outcome:
        raise RunnerError("no daemon")

    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main(ARGS) == 1
    assert "no daemon" in capsys.readouterr().err


def test_cli_rejects_malformed_config() -> None:
    with pytest.raises(SystemExit):
        cli.main([*ARGS, "--config=NOVALUE"])
