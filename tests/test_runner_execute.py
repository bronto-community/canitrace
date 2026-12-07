import json
from pathlib import Path
from typing import Any

import pytest

import canitrace
from canitrace.documents import digest, validate
from canitrace.mock.openai_chat import script_sha256
from canitrace.rubric import load_scenario
from canitrace.runner import execute
from canitrace.runner.evidence import Harness
from canitrace.runner.execute import Execution, Result, RunnerError
from canitrace.runner.plan import Plan, make_plan
from tests.runner_helpers import (
    IMAGE_ID,
    RUN_ID,
    FakeDocker,
    fail,
    make_inputs,
    make_spec,
    raises,
    times_out,
)

CLEANUP = ["ps", "rm", "network ls", "network rm"]
HAPPY = [
    "network create",
    "create",
    "create",
    "create",
    "start",
    "exec",
    "start",
    "wait",
    "logs",
    "diff",
    "stop",
    "wait",
    "stop",
    "wait",
    *CLEANUP,
]


@pytest.fixture
def plan(tmp_path: Path) -> Plan:
    return make_plan(make_spec(), make_inputs(tmp_path))


def run(plan: Plan, docker: FakeDocker, **kwargs: Any) -> Execution:
    return execute.execute(plan, docker, timeout_seconds=30, sleep=lambda s: None, **kwargs)


def test_happy_path_order_and_capture(plan: Plan) -> None:
    docker = FakeDocker()
    result = run(plan, docker)
    assert docker.commands() == HAPPY
    assert result == Execution(0, False, b"subject out\n", b"subject err\n", b"C /tmp\n")
    assert docker.calls[1:4] == [c.argv for c in plan.containers]
    assert docker.calls[4] == ("docker", "start", plan.mock.name, plan.collector.name)
    assert docker.calls[7] == ("docker", "wait", plan.subject.name)
    assert docker.timeouts[7] == 30
    assert docker.calls[10] == ("docker", "stop", "--time=20", plan.collector.name)
    assert docker.calls[-4][-1] == f"--filter=label=canitrace.run_id={RUN_ID}"
    assert docker.calls[-3] == ("docker", "rm", "--force", "--volumes", "c1", "c2", "c3")
    assert docker.calls[-1] == ("docker", "network", "rm", "n1")


def test_timeout_kills_and_records(plan: Plan) -> None:
    subject_wait = ("docker", "wait", plan.subject.name)
    docker = FakeDocker({subject_wait: times_out(then=lambda argv: Result(0, b"137\n", b""))})
    result = run(plan, docker)
    assert result.timed_out
    assert result.exit_code == 137
    commands = docker.commands()
    assert commands[7:10] == ["wait", "kill", "wait"]
    assert docker.calls[8] == ("docker", "kill", plan.subject.name)
    assert commands[-4:] == CLEANUP


def test_timeout_when_kill_finds_it_already_gone(plan: Plan) -> None:
    subject_wait = ("docker", "wait", plan.subject.name)
    docker = FakeDocker(
        {
            subject_wait: times_out(then=lambda argv: Result(0, b"0\n", b"")),
            ("docker", "kill"): fail(stderr=b"is not running"),
        }
    )
    result = run(plan, docker)
    assert result.timed_out
    assert result.exit_code == 0


def test_failure_while_creating_still_cleans_up(plan: Plan) -> None:
    docker = FakeDocker({("docker", "create"): fail()})
    with pytest.raises(RunnerError, match="boom"):
        run(plan, docker)
    assert docker.commands() == ["network create", "create", *CLEANUP]


def test_interrupt_still_cleans_up(plan: Plan) -> None:
    subject_wait = ("docker", "wait", plan.subject.name)
    docker = FakeDocker({subject_wait: raises(KeyboardInterrupt())})
    with pytest.raises(KeyboardInterrupt):
        run(plan, docker)
    assert docker.commands()[-4:] == CLEANUP


def test_unclean_collector_shutdown_is_an_error(plan: Plan) -> None:
    collector_wait = ("docker", "wait", plan.collector.name)
    docker = FakeDocker({collector_wait: lambda argv: Result(0, b"2\n", b"")})
    with pytest.raises(RunnerError, match="did not shut down cleanly"):
        run(plan, docker)
    assert docker.commands()[-4:] == CLEANUP


def test_stopped_sandbox_container_fails_fast(plan: Plan) -> None:
    docker = FakeDocker(
        {
            ("docker", "exec"): fail(),
            ("docker", "inspect"): lambda argv: Result(0, b"/mock exited\n/c running\n", b""),
        }
    )
    with pytest.raises(RunnerError, match="stopped while starting"):
        run(plan, docker)
    assert docker.commands().count("exec") == 1


def test_readiness_is_polled_until_the_deadline(plan: Plan) -> None:
    docker = FakeDocker({("docker", "exec"): fail(stderr=b"connection refused")})
    with pytest.raises(RunnerError, match="did not become ready: connection refused"):
        run(plan, docker, ready_seconds=0)
    assert "start" not in docker.commands()[5:]


def test_ready_file_must_match(plan: Plan) -> None:
    def check(ready: dict[str, Any]) -> None:
        raise RunnerError("the mock serves something else")

    docker = FakeDocker()
    with pytest.raises(RunnerError, match="something else"):
        run(plan, docker, check_ready=check)
    assert docker.commands()[-4:] == CLEANUP


def test_cleanup_failure_after_a_good_run_is_an_error(plan: Plan) -> None:
    docker = FakeDocker({("docker", "network", "rm"): fail(stderr=b"active endpoints")})
    with pytest.raises(RunnerError, match="cleanup"):
        run(plan, docker)


def test_full_run_writes_manifest_and_index(tmp_path: Path) -> None:
    script = script_sha256(load_scenario("chat.basic", 1))
    ready = {"script_sha256": script, "mock_version": canitrace.__version__}
    answer = Result(0, json.dumps(ready).encode(), b"")
    docker = FakeDocker({("docker", "exec"): lambda argv: answer})
    harness = Harness("0.0.0", "d" * 40, dirty=True)
    times = iter(["2026-12-07T09:00:00Z", "2026-12-07T09:00:01Z", "2026-12-07T09:00:09Z"])
    outcome = execute.run(
        make_spec(), tmp_path, docker=docker, harness=harness, now=lambda: next(times)
    )
    run_dir = tmp_path / RUN_ID
    assert outcome.run_dir == run_dir.resolve()
    manifest = json.loads((run_dir / "manifest.json").read_bytes())
    index = json.loads((run_dir / "evidence-index.json").read_bytes())
    assert validate(manifest) == "run-manifest"
    assert validate(index) == "evidence-index"
    assert manifest["environment"]["image_digest"] == IMAGE_ID
    assert manifest["mock"] == {"version": canitrace.__version__, "script_sha256": script}
    assert index["manifest_sha256"] == digest(manifest)
    assert index["exit"] == {"code": 0, "timed_out": False}
    assert (index["started_at"], index["finished_at"]) == (
        "2026-12-07T09:00:01Z",
        "2026-12-07T09:00:09Z",
    )
    sizes = {a["path"]: a["size_bytes"] for a in index["artifacts"]}
    assert sizes["otlp-traces.jsonl"] == 0  # nothing emitted is still evidence
    assert sizes["stdout.txt"] == len(b"subject out\n")
    assert (run_dir / "lock" / "requirements.txt").is_file()
    # The collector config was mounted from a temporary file that is gone again.
    config_mount = next(
        a for c in docker.calls for a in c if a.startswith("--mount") and "collector.yaml" in a
    )
    assert not Path(config_mount.split("src=")[1].split(",")[0]).exists()

    with pytest.raises(RunnerError, match="already exists"):
        execute.run(make_spec(), tmp_path, docker=FakeDocker(), harness=harness)


def test_failed_run_leaves_a_manifest_but_no_index(tmp_path: Path) -> None:
    docker = FakeDocker({("docker", "exec"): fail()})
    harness = Harness("0.0.0", "d" * 40, dirty=True)
    with pytest.raises(RunnerError):
        execute.run(make_spec(), tmp_path, docker=docker, harness=harness, ready_seconds=0)
    assert (tmp_path / RUN_ID / "manifest.json").is_file()
    assert not (tmp_path / RUN_ID / "evidence-index.json").exists()


def test_missing_subject_image(tmp_path: Path) -> None:
    docker = FakeDocker({("docker", "image", "inspect"): fail()})
    with pytest.raises(RunnerError, match="no local image"):
        execute.run(make_spec(), tmp_path, docker=docker, harness=Harness("0", "d" * 40, False))
    assert not (tmp_path / RUN_ID).exists()


def test_only_docker_commands_run() -> None:
    with pytest.raises(ValueError, match="only docker"):
        execute.subprocess_docker(["sh", "-c", "true"], timeout=1)


def test_mock_image_tag_tracks_its_inputs() -> None:
    tag = execute.mock_image_tag()
    assert tag.startswith(f"canitrace-mock:{canitrace.__version__}-")
    assert tag == execute.mock_image_tag()
