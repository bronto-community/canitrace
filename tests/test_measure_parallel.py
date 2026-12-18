"""Measuring several cases at once (``canitrace.measure --jobs``), without Docker."""

import json
import shutil
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import Subject, load_subject
from canitrace.measure import MeasureError, Measurement, ensure_subject_image, measure
from canitrace.measure import __main__ as cli
from canitrace.measure.parallel import MAX_JOBS, Case, Done, next_case, plan_cases, run_cases
from canitrace.results import __main__ as results_cli
from canitrace.results import load_results
from canitrace.runner.dockercli import KeyedLocks, Result, RunnerError, StoppableDocker
from tests.results_helpers import RESULTS
from tests.test_evidence import _measurement  # pyright: ignore[reportPrivateUsage]
from tests.test_measure import HARNESS, RUBRIC, built, conformant
from tools import apply_measured, measured_goldens

OPENAI = load_subject("openai-python")
WAIT = 10.0
"""Seconds a test waits for threads that should meet; far more than they need."""


# --- planning -----------------------------------------------------------------------------


def test_every_layer_and_scenario_in_a_fixed_order() -> None:
    cases, notes = plan_cases([OPENAI])
    layers = ["L0", "L1", "L3", "L3-auto", "OBI"]
    assert sorted(OPENAI.layers) == sorted(layers)
    assert cases == [Case(OPENAI.id, layer, s) for layer in layers for s in OPENAI.scenarios]
    assert notes == []


def test_subjects_keep_their_order_and_count_once() -> None:
    other = load_subject("langgraph-python")
    cases, _ = plan_cases([other, OPENAI, other], ["L0"], ["chat.basic"])
    assert cases == [Case(other.id, "L0", "chat.basic"), Case(OPENAI.id, "L0", "chat.basic")]


def test_requested_layers_and_scenarios_a_subject_lacks_are_noted() -> None:
    cases, notes = plan_cases([OPENAI], ["OBI", "L2", "L0"], ["agent.loop", "chat.error", "nope"])
    assert cases == [Case(OPENAI.id, "L0", "chat.error"), Case(OPENAI.id, "OBI", "chat.error")]
    assert notes[0] == "openai-python has no layer L2"
    assert notes[1].startswith("openai-python skips scenario agent.loop: The SDK does not run")
    assert notes[2] == "openai-python does not drive scenario nope"


def test_obi_cases_are_one_group() -> None:
    assert Case("s", "OBI", "chat.basic").group == "OBI"
    assert Case("s", "L3", "chat.basic").group is None


def test_next_case_starts_grouped_cases_first_and_one_at_a_time() -> None:
    l0, l3 = Case("s", "L0", "chat.basic"), Case("s", "L3", "chat.basic")
    obi_a, obi_b = Case("s", "OBI", "chat.basic"), Case("s", "OBI", "chat.error")
    assert next_case([l0, obi_a, l3, obi_b], []) == obi_a
    assert next_case([l0, obi_b, l3], ["OBI"]) == l0
    assert next_case([obi_b], ["OBI"]) is None
    assert next_case([], []) is None


# --- running ------------------------------------------------------------------------------


class Recorder:
    """Work that records how many cases run at once, and which."""

    def __init__(self, delay: float = 0.0, fail: Sequence[Case] = ()) -> None:
        self.lock = threading.Lock()
        self.running: list[Case] = []
        self.most = 0
        self.overlaps: list[tuple[Case, ...]] = []
        self.delay, self.fail = delay, set(fail)
        self.threads: set[str] = set()

    def __call__(self, case: Case) -> str:
        with self.lock:
            self.running.append(case)
            self.most = max(self.most, len(self.running))
            self.overlaps.append(tuple(self.running))
            self.threads.add(threading.current_thread().name)
        try:
            time.sleep(self.delay)
            if case in self.fail:
                raise MeasureError(f"{case} failed")
            return str(case)
        finally:
            with self.lock:
                self.running.remove(case)


def _cases(count: int, layer: str = "L0") -> list[Case]:
    return [Case(f"s{i:02d}", layer, "chat.basic") for i in range(count)]


def test_one_job_runs_in_order_in_the_calling_thread() -> None:
    work = Recorder(fail=[_cases(3)[1]])
    reported: list[tuple[int, Done[str]]] = []
    done = run_cases(_cases(3), work, jobs=1, report=lambda i, d: reported.append((i, d)))
    assert work.threads == {threading.current_thread().name}
    assert work.most == 1
    assert [i for i, _ in reported] == [0, 1, 2]
    assert [d.value for d in done] == ["s00 L0 chat.basic", None, "s02 L0 chat.basic"]
    assert isinstance(done[1].error, MeasureError)


@pytest.mark.parametrize("jobs", [2, MAX_JOBS])
def test_several_jobs_run_at_once_but_no_more(jobs: int) -> None:
    work = Recorder(delay=0.05)
    done = run_cases(_cases(10), work, jobs=jobs, report=lambda i, d: None)
    assert work.most == jobs
    assert [d.case for d in done] == _cases(10)


def test_cases_meet_when_running_at_once() -> None:
    """Not just counted: two cases really wait for each other in different threads."""
    meet = threading.Barrier(2, timeout=WAIT)
    done = run_cases(_cases(2), lambda c: meet.wait(), jobs=2, report=lambda i, d: None)
    assert all(d.error is None for d in done)


def test_obi_cases_never_overlap_and_others_run_beside_them() -> None:
    cases = [*_cases(3, "OBI"), *_cases(6, "L3")]
    work = Recorder(delay=0.05)
    run_cases(cases, work, jobs=3, report=lambda i, d: None)
    assert all(sum(c.layer == "OBI" for c in group) <= 1 for group in work.overlaps)
    assert any(len(group) > 1 and group[0].layer == "OBI" for group in work.overlaps)


def test_outcomes_are_reported_in_plan_order_whatever_finishes_first() -> None:
    cases = _cases(4)
    first_may_finish = threading.Event()

    def work(case: Case) -> str:
        if case == cases[0]:
            assert first_may_finish.wait(WAIT)
        return str(case)

    reported: list[int] = []

    def report(position: int, done: Done[str]) -> None:
        reported.append(position)

    before_first: list[list[int]] = []

    def watch() -> None:
        time.sleep(0.2)  # the later cases are done by now, and nothing may have been reported
        before_first.append(list(reported))
        first_may_finish.set()

    watcher = threading.Thread(target=watch)
    watcher.start()
    done = run_cases(cases, work, jobs=4, report=report)
    watcher.join()
    assert before_first == [[]]
    assert reported == [0, 1, 2, 3]
    assert [d.value for d in done] == [str(c) for c in cases]


def test_a_failed_case_does_not_stop_the_others() -> None:
    cases = _cases(5)
    done = run_cases(cases, Recorder(fail=[cases[2]]), jobs=3, report=lambda i, d: None)
    assert [d.error is None for d in done] == [True, True, False, True, True]


def test_an_interrupt_stops_the_running_cases_and_starts_no_more() -> None:
    """The interrupt arrives in the calling thread (here: while it reports the first case)."""
    cases = _cases(8)
    release = threading.Event()
    started: list[Case] = []

    def work(case: Case) -> str:
        started.append(case)
        if case != cases[0]:
            assert release.wait(WAIT)
        return str(case)

    def report(position: int, done: Done[str]) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_cases(cases, work, jobs=2, report=report, on_interrupt=release.set)
    assert release.is_set()
    assert sorted(started, key=str) == cases[:2]


def test_jobs_are_bounded() -> None:
    for jobs in (0, MAX_JOBS + 1):
        with pytest.raises(ValueError, match="jobs"):
            run_cases([], str, jobs=jobs, report=lambda i, d: None)


# --- shared images ------------------------------------------------------------------------


def test_keyed_locks_serialise_one_key_and_not_others() -> None:
    locks = KeyedLocks()
    inside = threading.Event()
    with locks.hold("a"):
        other = threading.Thread(target=lambda: _hold_and_set(locks, "b", threading.Event()))
        blocked = threading.Thread(target=lambda: _hold_and_set(locks, "a", inside))
        other.start()
        other.join(WAIT)
        assert not other.is_alive()  # "b" was free
        blocked.start()
        assert not inside.wait(0.2)  # "a" is held here
    assert inside.wait(WAIT)
    blocked.join(WAIT)


def _hold_and_set(locks: KeyedLocks, key: str, event: threading.Event) -> None:
    with locks.hold(key):
        event.set()


class SlowRegistry:
    """A thread-safe fake docker: an image exists once built; a build takes a while."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.images: set[str] = set()
        self.builds: list[str] = []

    def __call__(self, argv: Sequence[str], *, timeout: float) -> Result:
        if list(argv[:3]) == ["docker", "image", "inspect"]:
            with self.lock:
                return Result(0 if argv[3] in self.images else 1, b"[]", b"")
        if argv[1] == "build":
            tag = next(a.removeprefix("--tag=") for a in argv if a.startswith("--tag="))
            with self.lock:
                self.builds.append(tag)
            time.sleep(0.1)
            with self.lock:
                self.images.add(tag)
            return Result(0, b"", b"")
        raise AssertionError(f"unexpected {argv}")


def test_cases_sharing_an_image_build_it_once() -> None:
    """L0's cases and OBI's share L0's image: four threads ask for it, one builds it."""
    docker = SlowRegistry()
    layer = OPENAI.layers["L0"]
    tags: list[str] = []
    threads = [
        threading.Thread(target=lambda: tags.append(ensure_subject_image(OPENAI, layer, docker)))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
    assert len(docker.builds) == 1
    assert len(set(tags)) == 1
    assert len(tags) == 4


def test_parallel_measurements_write_what_serial_ones_do(tmp_path: Path) -> None:
    """Same directories and the same result documents, whatever the number of jobs."""
    cases, _ = plan_cases([OPENAI], ["L0", "L3"], ["chat.basic", "chat.error"])

    def measured(out: Path, jobs: int) -> dict[str, Any]:
        def work(case: Case) -> Measurement:
            return measure(
                OPENAI,
                case.layer,
                case.scenario,
                out=out,
                rubric=RUBRIC,
                scorer_version="0.0.0",
                scorer_commit=HARNESS.commit,
                run=conformant(case.scenario.removeprefix("chat.")),
                build=built,
                repeats=2,
            )

        done = run_cases(cases, work, jobs=jobs, report=lambda i, d: None)
        assert all(d.error is None for d in done)
        # Run ids are fresh UUIDs, so the evidence digests differ; the checks may not.
        return {
            str(p.parent.relative_to(out)): json.loads(p.read_bytes())["checks"]
            for p in sorted(out.rglob("result.json"))
        }

    serial = measured(tmp_path / "serial", 1)
    parallel = measured(tmp_path / "parallel", 4)
    assert len(serial) == len(cases)
    assert parallel == serial


# --- stopping docker commands -------------------------------------------------------------


def _executable(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        pytest.skip(f"no {name} on PATH")
    return found


def test_stoppable_docker_runs_commands() -> None:
    docker = StoppableDocker(_executable("echo"))
    assert docker(["docker", "ps", "--quiet"], timeout=WAIT) == Result(0, b"ps --quiet\n", b"")


def test_stop_kills_running_commands_and_refuses_new_ones() -> None:
    docker = StoppableDocker(_executable("sleep"))
    results: list[Result] = []
    waiting = threading.Thread(target=lambda: results.append(docker(["docker", "30"], timeout=60)))
    waiting.start()
    deadline = time.monotonic() + WAIT
    while docker.stop() == 0 and time.monotonic() < deadline:
        time.sleep(0.01)  # until the command is running, then stop kills it
    waiting.join(WAIT)
    assert not waiting.is_alive()
    assert results[0].code != 0
    assert docker.stopped
    for argv in (["docker", "build", "x"], ["docker", "network", "create", "x"]):
        with pytest.raises(RunnerError, match="stopped"):
            docker(argv, timeout=WAIT)
    # Cleanup still works: listing and removing are not refused.
    cleaning = StoppableDocker(_executable("true"))
    cleaning.stop()
    assert cleaning(["docker", "rm", "--force", "x"], timeout=WAIT).code == 0
    assert cleaning(["docker", "network", "rm", "x"], timeout=WAIT).code == 0


# --- the CLI ------------------------------------------------------------------------------


def _fake_measure(tmp_path: Path, fail: str | None = None) -> Any:
    def fake(subject: Subject, layer: str, scenario: str, **kwargs: Any) -> Measurement:
        if scenario == fail:
            raise MeasureError(f"{scenario} went wrong")
        summary: dict[str, Any] = {"flaky_checks": [], "outcomes": {"span.kind": ["pass", "pass"]}}
        return Measurement(tmp_path / subject.id / layer / scenario, {}, summary, ())

    return fake


@pytest.mark.parametrize("jobs", ["1", "3"])
def test_cli_prints_one_summary_per_case_in_order(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    jobs: str,
) -> None:
    monkeypatch.setattr(cli, "measure", _fake_measure(tmp_path, fail="chat.error"))
    monkeypatch.setattr(cli, "harness_info", lambda: HARNESS)
    argv = ["--subject=openai-python", "--layer=L3", "--layer=L0", f"--jobs={jobs}"]
    assert cli.main(argv) == 1
    out, err = capsys.readouterr()
    printed = [Path(json.loads(line)["directory"]) for line in out.splitlines()]
    expected = [
        tmp_path / "openai-python" / layer / scenario
        for layer in ("L0", "L3")
        for scenario in OPENAI.scenarios
        if scenario != "chat.error"
    ]
    assert printed == expected
    assert "openai-python L0 chat.error: chat.error went wrong" in err
    assert "openai-python L3 chat.error: chat.error went wrong" in err


def test_cli_caps_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[int] = []

    def fake_run_cases(cases: Sequence[Case], work: Any, *, jobs: int, **kwargs: Any) -> list[Any]:
        seen.append(jobs)
        return []

    monkeypatch.setattr(cli, "run_cases", fake_run_cases)
    monkeypatch.setattr(cli, "harness_info", lambda: HARNESS)
    assert cli.main(["--subject=openai-python", "--jobs=9"]) == 0
    assert seen == [MAX_JOBS]
    assert f"capped at {MAX_JOBS}" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["--subject=openai-python", "--jobs=0"])


def test_cli_notes_what_it_leaves_out_and_fails_with_nothing_left(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "harness_info", lambda: HARNESS)
    assert cli.main(["--subject=openai-python", "--layer=L3", "--scenario=agent.loop"]) == 1
    err = capsys.readouterr().err
    assert "not measured: openai-python skips scenario agent.loop" in err
    assert "nothing to measure" in err


def test_cli_needs_subjects_or_all() -> None:
    with pytest.raises(SystemExit):
        cli.main(["--layer=L3"])
    with pytest.raises(SystemExit):
        cli.main(["--all", "--subject=openai-python"])


# --- goldens from measurements ------------------------------------------------------------


def test_goldens_rewrite_what_was_measured_and_keep_the_rest(tmp_path: Path) -> None:
    out = tmp_path / "measurements"
    for layer, scenario, outcome in (("L3", "chat.basic", "pass"), ("OBI", "tool.call", "fail")):
        directory = out / "openai-python" / layer / f"{scenario}.v1"
        directory.mkdir(parents=True)
        summary = {"outcomes": {"span.kind": [outcome, None]}}
        (directory / "summary.json").write_text(json.dumps(summary), "utf-8")
    goldens = tmp_path / "goldens"
    goldens.mkdir()
    kept = {"L0": {"chat.basic": {"span.kind": ["missing", "missing"]}}}
    (goldens / "openai-python.json").write_text(json.dumps(kept), "utf-8")

    assert measured_goldens.main([str(out), f"--goldens={goldens}"]) == 0
    text = (goldens / "openai-python.json").read_text("utf-8")
    assert json.loads(text) == {
        "L0": {"chat.basic": {"span.kind": ["missing", "missing"]}},
        "L3": {"chat.basic": {"span.kind": ["pass", None]}},
        "OBI": {"tool.call": {"span.kind": ["fail", None]}},
    }
    assert text == measured_goldens.format_golden(json.loads(text))


def test_goldens_need_measurements(tmp_path: Path) -> None:
    assert measured_goldens.main([str(tmp_path), f"--goldens={tmp_path}"]) == 1


# --- taking in the workflow's artifact ----------------------------------------------------


def _artifact(tmp_path: Path) -> Path:
    """A `measured` artifact as the measure workflow lays it out."""
    artifact = tmp_path / "measured"
    measurement = _measurement(tmp_path)
    add = [
        "add",
        str(measurement),
        f"--to={artifact / 'results'}",
        f"--evidence-store={artifact / 'evidence-store'}",
    ]
    assert results_cli.main(add) == 0
    goldens = artifact / apply_measured.GOLDENS
    goldens.mkdir(parents=True)
    (goldens / "openai-python.json").write_text("{}\n", "utf-8")
    return artifact


def _checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    shutil.copytree(RESULTS, root / "results")
    return root


def test_the_artifact_is_placed_where_the_checkout_keeps_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    artifact, root = _artifact(tmp_path), _checkout(tmp_path)
    uploads: list[list[str]] = []

    def upload(argv: list[str]) -> int:
        uploads.append(argv)
        return 0

    monkeypatch.setattr(apply_measured.evidence_cli, "main", upload)
    assert apply_measured.main([str(artifact), f"--root={root}", "--dry-run"]) == 0

    entry = root / "results" / "openai-python" / "L3" / "chat.basic.v1"
    measured = artifact / "results" / "openai-python" / "L3" / "chat.basic.v1"
    assert (entry / "result.json").read_bytes() == (measured / "result.json").read_bytes()
    assert (root / apply_measured.GOLDENS / "openai-python.json").read_text("utf-8") == "{}\n"
    bundles = sorted(p.name for p in (root / "evidence-store").iterdir())
    assert bundles == sorted(p.name for p in (artifact / "evidence-store").iterdir())
    assert len(bundles) == 3
    assert load_results(root / "results")
    assert uploads == [
        [
            "upload",
            f"--results={root / 'results'}",
            f"--store={root / 'evidence-store'}",
            "--dry-run",
        ]
    ]


def test_an_artifact_with_missing_evidence_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifact, root = _artifact(tmp_path), _checkout(tmp_path)
    result = root / "results" / "openai-python" / "L3" / "chat.basic.v1" / "result.json"
    before = result.read_bytes()
    next((artifact / "evidence-store").iterdir()).unlink()
    assert apply_measured.main([str(artifact), f"--root={root}", "--no-upload"]) == 1
    assert "no evidence bundle for" in capsys.readouterr().err
    assert result.read_bytes() == before
    assert not (root / "evidence-store").exists()
