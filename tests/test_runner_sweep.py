"""Removing the sandboxes of runs that are gone (runner.sweep, ADR-0012), with a fake daemon."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from canitrace.runner import __main__ as cli
from canitrace.runner import execute, sweep
from canitrace.runner.dockercli import DockerTimeout, Result
from canitrace.runner.evidence import Harness
from canitrace.runner.plan import LABEL, PlanError, make_plan
from canitrace.runner.sweep import OWNER_HOST, OWNER_PID, OWNER_STARTED
from tests.runner_helpers import RUN_ID, FakeDocker, make_inputs, make_spec

HOST = "builder-1"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
DEAD = "11111111-1111-4111-8111-111111111111"
LIVE = "22222222-2222-4222-8222-222222222222"
OLD = "33333333-3333-4333-8333-333333333333"
YOUNG = "44444444-4444-4444-8444-444444444444"
ELSEWHERE = "55555555-5555-4555-8555-555555555555"


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


class Daemon:
    """A docker daemon with labelled containers and networks; answers the commands sweep uses."""

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.networks: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, ...]] = []
        self.fail_rm: bytes | None = None

    def add_run(
        self,
        run_id: str,
        *,
        owner: dict[str, str] | None = None,
        created: datetime = NOW,
        roles: Sequence[str] = ("mock", "collector", "subject"),
        state: str = "running",
    ) -> None:
        labels = {LABEL: run_id, **(owner or {})}
        for role in roles:
            name = f"canitrace-{run_id}-{role}"
            self.containers[f"id-{name}"] = {
                "Id": f"id-{name}",
                "Name": f"/{name}",
                "Created": stamp(created),
                "State": {"Status": state},
                "Config": {"Labels": {**labels, "canitrace.role": role}},
            }
        name = f"canitrace-{run_id}"
        self.networks[f"id-{name}"] = {
            "Id": f"id-{name}",
            "Name": name,
            "Created": created.strftime("%Y-%m-%dT%H:%M:%S.5+00:00"),
            "Labels": dict(labels),
        }

    def __call__(self, argv: Sequence[str], *, timeout: float) -> Result:
        self.calls.append(tuple(argv))
        assert timeout <= 120
        has_label = f"--filter=label={LABEL}" in argv
        if argv[1] == "ps":
            ids = [i for i, c in self.containers.items() if LABEL in c["Config"]["Labels"]]
            return Result(0, "\n".join(ids if has_label else self.containers).encode(), b"")
        if tuple(argv[1:3]) == ("network", "ls"):
            ids = [i for i, n in self.networks.items() if LABEL in n["Labels"]]
            return Result(0, "\n".join(ids).encode(), b"")
        if argv[1] == "inspect":
            found = [self.containers[i] for i in argv[3:] if i in self.containers]
            code = 0 if len(found) == len(argv[3:]) else 1
            return Result(code, json.dumps(found).encode(), b"Error: No such object")
        if tuple(argv[1:3]) == ("network", "inspect"):
            found = [self.networks[i] for i in argv[3:] if i in self.networks]
            return Result(0, json.dumps(found).encode(), b"")
        if argv[1] == "rm":
            if self.fail_rm is not None:
                return Result(1, b"", self.fail_rm)
            for i in argv[4:]:
                self.containers.pop(i, None)
            return Result(0, b"", b"")
        if tuple(argv[1:3]) == ("network", "rm"):
            if argv[3] not in self.networks:
                return Result(1, b"", b"Error: No such network: " + argv[3].encode())
            del self.networks[argv[3]]
            return Result(0, b"", b"")
        raise AssertionError(f"unexpected {argv}")

    def run_ids(self) -> set[str]:
        labels = [c["Config"]["Labels"] for c in self.containers.values()]
        labels += [n["Labels"] for n in self.networks.values()]
        return {item[LABEL] for item in labels if LABEL in item}


def owner(pid: int, host: str = HOST, started: str = "Wed Dec  9 10:00:00 2026") -> dict[str, str]:
    return {OWNER_HOST: host, OWNER_PID: str(pid), OWNER_STARTED: started}


def alive_pids(*pids: int) -> Callable[[int, str | None], bool]:
    def alive(pid: int, started: str | None) -> bool:
        return pid in pids

    return alive


def populated() -> Daemon:
    daemon = Daemon()
    daemon.add_run(DEAD, owner=owner(4001), state="exited")
    daemon.add_run(LIVE, owner=owner(4002), created=NOW - timedelta(days=3))
    daemon.add_run(OLD, created=NOW - timedelta(hours=7))  # no owner labels: an older harness
    daemon.add_run(YOUNG, created=NOW - timedelta(hours=2))
    daemon.add_run(ELSEWHERE, owner=owner(4001, host="other-host"))
    daemon.containers["id-unrelated"] = {
        "Id": "id-unrelated",
        "Name": "/unrelated",
        "Created": stamp(NOW - timedelta(days=30)),
        "State": {"Status": "exited"},
        "Config": {"Labels": {"canitrace.role": "mock"}},  # no run id: never ours to judge
    }
    daemon.add_run("not-a-uuid", owner=owner(4001))
    return daemon


def do_sweep(daemon: Daemon, **kwargs: Any) -> sweep.Sweep:
    return sweep.sweep(daemon, host=HOST, alive=alive_pids(4002), now=lambda: NOW, **kwargs)


def test_removes_only_runs_that_are_gone() -> None:
    daemon = populated()
    found = do_sweep(daemon)
    verdicts = {v.run_id: v for v in found.verdicts}
    assert {r for r, v in verdicts.items() if v.remove} == {DEAD, OLD}
    assert set(verdicts) == {DEAD, LIVE, OLD, YOUNG, ELSEWHERE}
    assert "owner process 4001 is gone" in verdicts[DEAD].reason
    assert "owner process 4002 runs" in verdicts[LIVE].reason  # however old
    assert "no owner labels" in verdicts[YOUNG].reason
    assert "another host" in verdicts[ELSEWHERE].reason
    assert found.problems == []
    assert daemon.run_ids() == {LIVE, YOUNG, ELSEWHERE, "not-a-uuid"}
    assert "id-unrelated" in daemon.containers


def test_dry_run_removes_nothing() -> None:
    daemon = populated()
    found = do_sweep(daemon, dry_run=True)
    assert {v.run_id for v in found.verdicts if v.remove} == {DEAD, OLD}
    assert not [c for c in daemon.calls if "rm" in c]
    line = sweep.describe(next(v for v in found.verdicts if v.run_id == DEAD), dry_run=True)
    assert line.startswith(f"would remove run {DEAD}: owner process 4001 is gone: ")
    assert f"canitrace-{DEAD}-mock (exited)" in line
    assert f"canitrace-{DEAD} (network)" in line


def test_only_the_given_runs() -> None:
    daemon = populated()
    found = do_sweep(daemon, run_ids=[OLD])
    assert [v.run_id for v in found.verdicts] == [OLD]
    assert DEAD in daemon.run_ids()
    assert OLD not in daemon.run_ids()


def test_stale_age_is_adjustable() -> None:
    daemon = populated()
    found = do_sweep(daemon, dry_run=True, stale_seconds=3600)
    assert {v.run_id for v in found.verdicts if v.remove} == {DEAD, OLD, YOUNG}


def test_a_young_member_keeps_an_unowned_run() -> None:
    daemon = Daemon()
    daemon.add_run(OLD, created=NOW - timedelta(hours=7))
    daemon.containers["id-late"] = {
        "Id": "id-late",
        "Name": "/late",
        "Created": stamp(NOW - timedelta(minutes=5)),
        "State": {"Status": "created"},
        "Config": {"Labels": {LABEL: OLD}},
    }
    assert not do_sweep(daemon).verdicts[0].remove


def test_unparsable_creation_time_counts_as_new() -> None:
    daemon = Daemon()
    daemon.add_run(OLD, created=NOW - timedelta(hours=7))
    for container in daemon.containers.values():
        container["Created"] = "yesterday"
    assert not do_sweep(daemon).verdicts[0].remove


def test_removal_is_idempotent() -> None:
    daemon = populated()
    verdict = next(v for v in do_sweep(daemon, dry_run=True).verdicts if v.run_id == DEAD)
    assert sweep.remove(daemon, verdict) == []
    assert sweep.remove(daemon, verdict) == []  # already gone: not a problem
    daemon.fail_rm = b"Error response from daemon: No such container: x"
    assert sweep.remove(daemon, verdict) == []


def test_removal_problems_are_reported() -> None:
    daemon = populated()
    daemon.fail_rm = b"daemon is busy"
    found = do_sweep(daemon)
    assert any("daemon is busy" in p for p in found.problems)


def test_removal_timeout_is_a_problem_not_a_crash() -> None:
    daemon = populated()
    verdict = next(v for v in do_sweep(daemon, dry_run=True).verdicts if v.run_id == DEAD)

    def slow(argv: Sequence[str], *, timeout: float) -> Result:
        raise DockerTimeout(" ".join(argv[:3]))

    assert len(sweep.remove(slow, verdict)) == 2


def test_a_container_that_vanishes_while_listing_is_skipped() -> None:
    daemon = populated()
    real = daemon.__call__

    def vanishing(argv: Sequence[str], *, timeout: float) -> Result:
        if argv[1] == "inspect":
            daemon.containers.pop(f"id-canitrace-{DEAD}-mock", None)
        return real(argv, timeout=timeout)

    resources = sweep.find(vanishing)
    assert f"canitrace-{DEAD}-mock" not in {r.name for r in resources}
    assert f"canitrace-{DEAD}-collector" in {r.name for r in resources}


def test_owner_alive_for_real_processes() -> None:
    started = sweep.process_started(os.getpid())
    if started is None:
        pytest.skip("ps cannot tell process start times here")
    assert sweep.owner_alive(os.getpid(), started)
    assert sweep.owner_alive(os.getpid(), None)
    assert not sweep.owner_alive(os.getpid(), "Thu Jan  1 00:00:00 1970")  # a reused PID
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], check=True,
                          capture_output=True, text=True)  # fmt: skip
    assert not sweep.owner_alive(int(done.stdout), None)


def test_owner_labels_name_this_process() -> None:
    labels = dict(item.split("=", 1) for item in sweep.owner_labels())
    assert labels[OWNER_PID] == str(os.getpid())
    assert labels[OWNER_HOST]
    assert labels.get(OWNER_STARTED, "") == (sweep.process_started(os.getpid()) or "")


def test_plan_puts_owner_labels_on_everything(tmp_path: Path) -> None:
    owner_labels = (f"{OWNER_HOST}=h", f"{OWNER_PID}=42", f"{OWNER_STARTED}=Wed Dec  9 2026")
    plan = make_plan(make_spec(), make_inputs(tmp_path, owner_labels=owner_labels))
    for argv in (plan.network_argv, *(c.argv for c in plan.containers)):
        for item in owner_labels:
            assert f"--label={item}" in argv
    with pytest.raises(PlanError, match="owner label"):
        make_plan(make_spec(), make_inputs(tmp_path, owner_labels=("canitrace.run_id=x",)))


def test_run_sweeps_before_it_creates_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sweep.socket, "gethostname", lambda: HOST)
    monkeypatch.setattr(sweep, "owner_alive", alive_pids())
    daemon = Daemon()
    daemon.add_run(DEAD, owner=owner(4001))

    def answer(argv: Sequence[str]) -> Result:
        return daemon(argv, timeout=60)

    docker = FakeDocker(
        {
            ("docker", "ps", "--all", "--quiet", "--no-trunc"): answer,
            ("docker", "inspect", "--type=container"): answer,
            ("docker", "network", "ls", "--quiet", "--no-trunc"): answer,
            ("docker", "network", "inspect"): answer,
            ("docker", "rm", "--force", "--volumes", f"id-canitrace-{DEAD}-mock"): answer,
            ("docker", "network", "rm", f"id-canitrace-{DEAD}"): answer,
        }
    )
    with pytest.raises(execute.RunnerError):  # the fake's ready file does not match: fine here
        execute.run(
            make_spec(), tmp_path, docker=docker, harness=Harness("0", "d" * 40, False),
            ready_seconds=0,
        )  # fmt: skip
    assert daemon.run_ids() == set()
    first_create = next(i for i, c in enumerate(docker.calls) if c[1:3] == ("network", "create"))
    last_rm = max(i for i, c in enumerate(docker.calls) if c[1] == "rm" and DEAD in c[-1])
    assert last_rm < first_create
    assert f"removed run {DEAD}" in capsys.readouterr().err


def test_a_failing_sweep_does_not_stop_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    docker = FakeDocker({("docker", "ps", "--all", "--quiet", "--no-trunc"): failing})
    with pytest.raises(execute.RunnerError, match="mock serves something else"):
        execute.run(make_spec(), tmp_path, docker=docker, harness=Harness("0", "d" * 40, False))
    assert "sweeping leftover sandboxes failed" in capsys.readouterr().err
    assert ("docker", "network", "create") in {c[:3] for c in docker.calls}


def failing(argv: Sequence[str]) -> Result:
    return Result(1, b"", b"permission denied")


def test_cleanup_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daemon = populated()
    monkeypatch.setattr(sweep.socket, "gethostname", lambda: HOST)
    monkeypatch.setattr(sweep, "owner_alive", alive_pids(4002))
    monkeypatch.setattr(sweep, "sweep", _pinned_now(sweep.sweep))
    assert cli.cleanup(["--dry-run"], docker=daemon) == 0
    out = capsys.readouterr().out.splitlines()
    assert sum(line.startswith("would remove run") for line in out) == 2
    assert sum(line.startswith("keeping run") for line in out) == 3
    assert DEAD in daemon.run_ids()

    assert cli.cleanup([f"--run-id={DEAD}"], docker=daemon) == 0
    assert DEAD not in daemon.run_ids()
    assert OLD in daemon.run_ids()

    daemon.fail_rm = b"daemon is busy"
    assert cli.cleanup([], docker=daemon) == 1
    assert "daemon is busy" in capsys.readouterr().err


def _pinned_now(real: Any) -> Any:
    def pinned(*args: Any, **kwargs: Any) -> sweep.Sweep:
        return real(*args, now=lambda: NOW, **kwargs)

    return pinned


def test_cleanup_command_is_routed_from_main(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Sequence[str]] = []

    def fake(argv: Sequence[str]) -> int:
        seen.append(argv)
        return 0

    monkeypatch.setattr(cli, "cleanup", fake)
    assert cli.main(["cleanup", "--dry-run"]) == 0
    assert seen == [["--dry-run"]]


def _signal_self(sig: signal.Signals) -> None:
    os.kill(os.getpid(), sig)
    for _ in range(1000):  # the handler runs between bytecodes
        pass
    raise AssertionError(f"{sig.name} did not interrupt")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_signals_take_the_interrupt_path(sig: signal.Signals) -> None:
    before = signal.getsignal(sig)
    with pytest.raises(KeyboardInterrupt), execute.signals_interrupt():
        _signal_self(sig)
    assert signal.getsignal(sig) == before


def test_sigterm_during_a_run_still_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    removed: list[str] = []

    def plan_and_die(plan: Any, docker: Any, *args: Any) -> Any:
        _signal_self(signal.SIGTERM)

    monkeypatch.setattr(execute, "_execute", plan_and_die)

    def fake_cleanup(docker: object, run_id: str) -> list[str]:
        removed.append(run_id)
        return []

    monkeypatch.setattr(execute, "cleanup", fake_cleanup)
    plan = make_plan(make_spec(), make_inputs(Path("/nonexistent")))
    with pytest.raises(KeyboardInterrupt), execute.signals_interrupt():
        execute.execute(plan, FakeDocker(), timeout_seconds=1)
    assert removed == [RUN_ID]
