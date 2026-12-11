"""Layer OBI in the runner: the sidecar's plan, its policy exception, the gate and the run order
(ADR-0021). The real thing runs in tests/sandbox/test_measure_obi.py."""

import fnmatch
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import canitrace
from canitrace.documents import DocumentError, validate
from canitrace.mock.openai_chat import script_sha256
from canitrace.rubric import load_scenario
from canitrace.runner import evidence, execute, launcher, obi, policy
from canitrace.runner.evidence import Harness
from canitrace.runner.execute import Execution, Result, RunnerError
from canitrace.runner.plan import ObiInputs, Plan, PlanError, make_plan, obi_config, pinned_images
from tests.runner_helpers import (
    IMAGE_ID,
    RUN_ID,
    FakeDocker,
    Handler,
    fail,
    make_inputs,
    make_spec,
    times_out,
)

COMMAND = ("/bin/sh", "/opt/subject/start.sh")
"""An image's own command, run behind the gate when a spec declares no start."""
OBI_IMAGE = pinned_images()["obi"].reference
ROLES = ("mock", "collector", "subject", "obi")


def obi_inputs(tmp_path: Path) -> ObiInputs:
    return ObiInputs(OBI_IMAGE, tmp_path / "obi.yaml", COMMAND)


@pytest.fixture
def plan(tmp_path: Path) -> Plan:
    spec = make_spec(layer_id="OBI", layer_config={})
    return make_plan(spec, make_inputs(tmp_path, obi=obi_inputs(tmp_path)))


def argv_of(plan_: Plan, role: str) -> list[str]:
    return list({c.role: c for c in plan_.containers}[role].argv)


# --- the plan -------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_every_container_meets_the_policy(plan: Plan, role: str) -> None:
    assert policy.violations(argv_of(plan, role), role, plan.network) == []


def test_the_subject_stays_fully_hardened(plan: Plan) -> None:
    subject = argv_of(plan, "subject")
    for flag in policy.hardening("subject", plan.network):
        assert flag in subject, flag
    assert "--user=65532:65532" in subject
    assert not [a for a in subject if a.startswith(("--cap-add=", "--pid=", "--mount="))]


def test_the_subject_runs_its_own_command_behind_the_gate(plan: Plan) -> None:
    subject = argv_of(plan, "subject")
    assert "--entrypoint=python" in subject
    image = subject.index(IMAGE_ID)
    assert subject[image + 1 :] == ["-I", "-B", "-c", obi.GATE, *COMMAND]


def test_the_declared_start_runs_behind_the_gate(tmp_path: Path) -> None:
    """ADR-0029: the gate wraps the layer's declared start, not the image's command."""
    spec = make_spec(layer_id="OBI", layer_config={}, layer_start="python {entrypoint}")
    subject = argv_of(make_plan(spec, make_inputs(tmp_path, obi=obi_inputs(tmp_path))), "subject")
    image = subject.index(IMAGE_ID)
    assert subject[image + 1 :] == [
        "-I",
        "-B",
        "-c",
        obi.GATE,
        *launcher.command("python", "python {entrypoint}"),
    ]


def test_obi_gets_exactly_its_privileges(plan: Plan) -> None:
    sidecar = argv_of(plan, "obi")
    caps = sorted(a.removeprefix("--cap-add=") for a in sidecar if a.startswith("--cap-add="))
    assert caps == sorted(obi.CAPABILITIES)
    assert f"--pid=container:{plan.subject.name}" in sidecar
    for flag in ("--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=0:0"):
        assert flag in sidecar
    assert f"--network={plan.network}" in sidecar
    assert "--init" not in sidecar
    mounts = [a for a in sidecar if a.startswith("--mount")]
    assert mounts == [
        f"--mount=type=bind,src={plan_config(plan)},dst={obi.CONFIG_FILE},readonly",
    ]
    assert f"--env=OTEL_EBPF_CONFIG_PATH={obi.CONFIG_FILE}" in sidecar
    assert sidecar[-1] == OBI_IMAGE
    assert plan.containers[-1] is plan.obi
    assert plan.sandbox == (plan.mock, plan.collector, plan.subject)


def plan_config(plan: Plan) -> str:
    mount = next(a for a in argv_of(plan, "obi") if a.startswith("--mount"))
    return mount.split("src=")[1].split(",")[0]


@pytest.mark.parametrize("role", ROLES)
def test_dropping_any_required_flag_is_caught(plan: Plan, role: str) -> None:
    argv = argv_of(plan, role)
    required = [*policy.hardening(role, plan.network), *policy.privileges(role, plan.network)]
    for flag in required:
        weakened = [a for a in argv if a != flag]
        assert f"missing {flag}" in policy.violations(weakened, role, plan.network), flag


OBI_FORBIDDEN = [
    "--privileged",
    "--cap-add=SYS_ADMIN",
    "--cap-add=NET_ADMIN",
    "--cap-add=BPF",  # given twice
    "--pid=host",
    "--network=host",
    "--userns=host",
    "--security-opt=seccomp=unconfined",
    "--security-opt=apparmor=unconfined",
    "--volume=/sys:/sys",
    "--mount=type=bind,src=/sys/fs/bpf,dst=/sys/fs/bpf",
    "--mount=type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly",
    "--device=/dev/mem",
    "--entrypoint=sh",
    "--user=65532:65532",
]


@pytest.mark.parametrize("extra", OBI_FORBIDDEN)
def test_obi_gets_nothing_more(plan: Plan, extra: str) -> None:
    argv = argv_of(plan, "obi")
    tampered = [*argv[:2], extra, *argv[2:]]
    assert policy.violations(tampered, "obi", plan.network) != []


def test_obi_must_join_this_runs_subject(plan: Plan) -> None:
    argv = [
        "--pid=container:someone-else" if a.startswith("--pid=") else a
        for a in argv_of(plan, "obi")
    ]
    problems = policy.violations(argv, "obi", plan.network)
    assert "option --pid=container:someone-else is not allowed for obi" in problems


@pytest.mark.parametrize("role", ["mock", "collector", "subject"])
@pytest.mark.parametrize(
    "extra", ["--cap-add=BPF", "--cap-add=PERFMON", "--pid=container:{subject}", "--user=0:0"]
)
def test_the_exception_is_obis_alone(plan: Plan, role: str, extra: str) -> None:
    argv = argv_of(plan, role)
    tampered = [*argv[:2], extra.format(subject=plan.subject.name), *argv[2:]]
    assert policy.violations(tampered, role, plan.network) != []


@pytest.mark.parametrize("role", ["mock", "collector"])
def test_only_the_subject_may_have_its_entrypoint_set(plan: Plan, role: str) -> None:
    argv = argv_of(plan, role)
    tampered = [*argv[:2], "--entrypoint=python", *argv[2:]]
    assert "option --entrypoint is not allowed" in policy.violations(tampered, role, plan.network)


def test_obi_inputs_go_with_layer_obi_only(tmp_path: Path) -> None:
    with pytest.raises(PlanError, match="for layer OBI and only for it"):
        make_plan(make_spec(layer_id="OBI"), make_inputs(tmp_path))
    with pytest.raises(PlanError, match="for layer OBI and only for it"):
        make_plan(make_spec(), make_inputs(tmp_path, obi=obi_inputs(tmp_path)))


def test_the_gate_needs_a_known_runtime_and_a_command(tmp_path: Path) -> None:
    ruby = make_spec(layer_id="OBI", runtime_name="ruby")
    with pytest.raises(PlanError, match="no program for runtime 'ruby'"):
        make_plan(ruby, make_inputs(tmp_path, obi=obi_inputs(tmp_path)))
    empty = ObiInputs(OBI_IMAGE, tmp_path / "obi.yaml", ())
    with pytest.raises(PlanError, match="no entrypoint or command"):
        make_plan(make_spec(layer_id="OBI"), make_inputs(tmp_path, obi=empty))


def test_obi_config() -> None:
    config = obi_config(make_spec(layer_id="OBI"))
    assert config["discovery"]["instrument"] == [{"exe_path": "*python*"}]
    assert config["discovery"]["exclude_otel_instrumented_services"] is False
    assert config["discovery"]["min_process_age"] == "0s"
    assert config["discovery"]["exclude_instrument"] == [{"cmd_args": f"*{obi.GATE_MARK}*"}]
    assert config["ebpf"]["buffer_sizes"]["http"] > 0
    genai = config["ebpf"]["payload_extraction"]["http"]["genai"]
    assert genai == {
        "openai": {"enabled": True},
        "anthropic": {"enabled": True},
        "bedrock": {"enabled": True},
        "gemini": {"enabled": True},
    }
    for signal_ in ("otel_traces_export", "otel_metrics_export"):
        assert config[signal_]["endpoint"] == "http://collector:4318"
        assert config[signal_]["protocol"] == "http/protobuf"
    assert "genai" in config["otel_traces_export"]["instrumentations"]
    with pytest.raises(ValueError, match="runtime 'ruby'"):
        obi.config(runtime="ruby", collector="http://collector:4318")


def test_a_deployment_config_has_no_harness_keys_or_wiring() -> None:
    """What a recipe shows (ADR-0029): OBI's instrumentation settings as measured, without the
    harness's timing and log level and without the sandbox's endpoints."""
    measured = obi_config(make_spec(layer_id="OBI"))
    assert obi.deployment_config(measured) == {
        "discovery": {
            "instrument": [{"exe_path": "*python*"}],
            "exclude_otel_instrumented_services": False,
        },
        "ebpf": measured["ebpf"],
        "otel_traces_export": {"protocol": "http/protobuf", "instrumentations": ["http", "genai"]},
        "otel_metrics_export": {"protocol": "http/protobuf"},
    }
    assert measured["log_level"] == "INFO"  # untouched


def test_obi_leaves_out_the_gate_and_instruments_the_waiting_process() -> None:
    """READY_LOG covers only the first process OBI instruments, so the gate's own process must not
    be instrumented: its command line has GATE_MARK (OBI's cmd_args glob), the waiting program's
    does not."""
    for gate, waiting in ((obi.GATE, obi.WAITER), (obi.NODE_GATE, obi.NODE_GATE.split("`")[1])):
        assert fnmatch.fnmatchcase(gate, f"*{obi.GATE_MARK}*")
        assert not fnmatch.fnmatchcase(waiting, f"*{obi.GATE_MARK}*")
        assert waiting in gate or repr(waiting) in gate  # the program the gate runs
    # The Java gate's waiting process is the JVM itself: its arguments are the gate's options
    # and the image's command, none of which has the mark.
    java = next(line for line in obi.JAVA_GATE.splitlines() if line.startswith('"$java"'))
    assert fnmatch.fnmatchcase(obi.JAVA_GATE, f"*{obi.GATE_MARK}*")
    assert not fnmatch.fnmatchcase(java, f"*{obi.GATE_MARK}*")
    assert not fnmatch.fnmatchcase(obi.GATES["java"][-1], f"*{obi.GATE_MARK}*")


def test_obi_config_for_node_differs_only_in_the_executable() -> None:
    """A Node.js subject's process is node (ADR-0026); everything else is the same."""
    python = obi.config(runtime="python", collector="http://collector:4318")
    node = obi.config(runtime="node", collector="http://collector:4318")
    assert node["discovery"].pop("instrument") == [{"exe_path": "*node*"}]
    python["discovery"].pop("instrument")
    assert node == python


def test_obi_config_for_java_turns_off_its_java_agent_injection() -> None:
    """A Java subject's process is java, and OBI's Java agent injection is off: the gate holds the
    JVM before it can be attached to (ADR-0032). A deployment keeps OBI's default."""
    python = obi.config(runtime="python", collector="http://collector:4318")
    java = obi.config(runtime="java", collector="http://collector:4318")
    assert java["discovery"].pop("instrument") == [{"exe_path": "*java*"}]
    assert java.pop("javaagent") == {"enabled": False}
    python["discovery"].pop("instrument")
    assert java == python
    measured = obi.config(runtime="java", collector="http://collector:4318")
    assert "javaagent" not in obi.deployment_config(measured)


def test_a_java_subject_runs_its_command_behind_the_java_gate(tmp_path: Path) -> None:
    spec = make_spec(layer_id="OBI", runtime_name="java")
    plan = make_plan(spec, make_inputs(tmp_path, obi=obi_inputs(tmp_path)))
    subject = list(plan.subject.argv)
    image = subject.index(IMAGE_ID)
    assert "--entrypoint=sh" in subject[:image]
    assert subject[image + 1 :] == ["-c", obi.JAVA_GATE, "canitrace-gate", *COMMAND]
    for name in ("USR1", "USR2", obi.GATE_EXIT, obi.JAVA_PAUSE, "-XX:+PauseAtStartup"):
        assert name in obi.JAVA_GATE


def test_a_node_subject_runs_its_command_behind_the_node_gate(tmp_path: Path) -> None:
    spec = make_spec(layer_id="OBI", runtime_name="node")
    plan = make_plan(spec, make_inputs(tmp_path, obi=obi_inputs(tmp_path)))
    subject = list(plan.subject.argv)
    image = subject.index(IMAGE_ID)
    assert "--entrypoint=node" in subject[:image]
    assert subject[image + 1 :] == ["-e", obi.NODE_GATE, *COMMAND]
    for name in (obi.GO_SIGNAL, obi.RELEASE_SIGNAL, obi.GATE_EXIT):
        assert name in obi.NODE_GATE


# --- the gate, for real ---------------------------------------------------------------------


def _wait_for(path: Path, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} did not appear"
        time.sleep(0.05)


def test_the_gate_holds_runs_reports_and_waits(tmp_path: Path) -> None:
    """The gate's protocol, outside Docker: nothing runs before the go signal, the exit code
    arrives through the FIFO, and the gate exits with it only once released."""
    fifo = tmp_path / "exit"
    marker = tmp_path / "ran"
    gate = obi.GATE.replace(obi.GATE_EXIT, str(fifo))
    child = f"open({str(marker)!r}, 'w').close(); raise SystemExit(3)"
    process = subprocess.Popen(  # noqa: S603 (a fixed argument list, no shell)
        [sys.executable, "-I", "-B", "-c", gate, sys.executable, "-c", child]
    )
    try:
        _wait_for(fifo)
        time.sleep(0.5)
        assert not marker.exists()  # held behind the gate
        os.kill(process.pid, getattr(signal, obi.GO_SIGNAL))
        assert fifo.read_text() == "3\n"
        assert marker.exists()
        time.sleep(0.2)
        assert process.poll() is None  # still there, keeping the PID namespace alive
        os.kill(process.pid, getattr(signal, obi.RELEASE_SIGNAL))
        assert process.wait(timeout=10) == 3
    finally:
        process.kill()
        process.wait()


def _gnu_env() -> bool:
    """The Node.js gate resets signals with GNU env's --default-signal, as in the subject image."""
    try:
        done = subprocess.run(
            ["/usr/bin/env", "--default-signal=PIPE", "true"], capture_output=True, check=False
        )
    except OSError:
        return False
    return done.returncode == 0


@pytest.mark.skipif(
    shutil.which("node") is None or not _gnu_env(), reason="needs node and GNU env (Linux)"
)
def test_the_node_gate_holds_runs_reports_and_waits(tmp_path: Path) -> None:
    """The Node.js gate keeps GATE's protocol, and the command keeps the gate's waiting PID."""
    fifo = tmp_path / "exit"
    marker = tmp_path / "ran"
    gate = obi.NODE_GATE.replace(repr(obi.GATE_EXIT), repr(str(fifo)))
    child = f"echo $$ > {marker}; exit 3"
    node = shutil.which("node") or "node"
    process = subprocess.Popen(  # noqa: S603 (a fixed argument list, no shell)
        [node, "-e", gate, "/bin/sh", "-c", child]
    )
    try:
        _wait_for(fifo)
        time.sleep(1)
        assert not marker.exists()  # held behind the gate
        os.kill(process.pid, getattr(signal, obi.GO_SIGNAL))
        assert fifo.read_text() == "3\n"
        assert marker.exists()
        time.sleep(0.2)
        assert process.poll() is None  # still there, keeping the PID namespace alive
        os.kill(process.pid, getattr(signal, obi.RELEASE_SIGNAL))
        assert process.wait(timeout=10) == 3
    finally:
        process.kill()
        process.wait()


FAKE_JAVA = """\
#!/bin/sh
# Stands in for HotSpot's PauseAtStartup: create the pause file, wait until it is removed.
for option in "$@"; do
  case "$option" in -XX:PauseAtStartupFile=*) pause=${option#*=} ;; esac
done
: > "$pause"
while [ -e "$pause" ]; do sleep 0.05; done
echo "$*" > "$MARKER"
exit 3
"""


def test_the_java_gate_holds_runs_reports_and_waits(tmp_path: Path) -> None:
    """The Java gate keeps GATE's protocol with a JVM paused at start-up: the command runs, with
    the pause options, only after the go signal, in the process started before it."""
    fifo, pause, marker = tmp_path / "exit", tmp_path / "pause", tmp_path / "ran"
    java = tmp_path / "java"
    java.write_text(FAKE_JAVA, "utf-8")
    java.chmod(0o755)
    gate = obi.JAVA_GATE.replace(obi.GATE_EXIT, str(fifo)).replace(obi.JAVA_PAUSE, str(pause))
    process = subprocess.Popen(  # noqa: S603 (a fixed argument list)
        ["/bin/sh", "-c", gate, "canitrace-gate", str(java), "-jar", "app.jar"],
        env={**os.environ, "MARKER": str(marker)},
    )
    try:
        _wait_for(fifo)
        _wait_for(pause)
        time.sleep(0.5)
        assert not marker.exists()  # held behind the gate
        os.kill(process.pid, getattr(signal, obi.GO_SIGNAL))
        assert fifo.read_text() == "3\n"
        assert marker.read_text().split() == [
            "-XX:+UnlockDiagnosticVMOptions",
            "-XX:+PauseAtStartup",
            f"-XX:PauseAtStartupFile={pause}",
            "-jar",
            "app.jar",
        ]
        time.sleep(0.3)
        assert process.poll() is None  # still there, keeping the PID namespace alive
        os.kill(process.pid, getattr(signal, obi.RELEASE_SIGNAL))
        assert process.wait(timeout=10) == 3
    finally:
        process.kill()
        process.wait()


# --- the run order --------------------------------------------------------------------------


def obi_docker(plan: Plan, overrides: dict[tuple[str, ...], Handler] | None = None) -> FakeDocker:
    assert plan.obi is not None
    ready = Result(0, b"", f"level=INFO {obi.READY_LOG}\n".encode())
    handlers: dict[tuple[str, ...], Handler] = {
        ("docker", "logs", plan.obi.name): lambda argv: ready
    }
    return FakeDocker(handlers | (overrides or {}))


def run(plan: Plan, docker: FakeDocker, **kwargs: Any) -> Execution:
    return execute.execute(plan, docker, timeout_seconds=30, sleep=lambda s: None, **kwargs)


def find(docker: FakeDocker, *argv: str) -> int:
    return docker.calls.index(tuple(argv))


def test_happy_path_order(plan: Plan) -> None:
    assert plan.obi is not None
    docker = obi_docker(plan)
    result = run(plan, docker)
    subject, sidecar = plan.subject.name, plan.obi.name
    order = [
        find(docker, "docker", "start", plan.mock.name, plan.collector.name),
        find(docker, "docker", "start", subject),
        find(docker, *plan.obi.argv),
        find(docker, "docker", "start", sidecar),
        find(docker, "docker", "logs", sidecar),
        find(docker, "docker", "kill", "--signal=SIGUSR1", subject),
        find(docker, "docker", "exec", subject, "cat", obi.GATE_EXIT),
        find(docker, "docker", "stop", f"--time={obi.STOP_SECONDS}", sidecar),
        find(docker, "docker", "kill", "--signal=SIGUSR2", subject),
        find(docker, "docker", "wait", subject),
        find(docker, "docker", "stop", "--time=20", plan.collector.name),
        find(docker, "docker", "stop", "--time=20", plan.mock.name),
    ]
    assert order == sorted(order)
    # The sandbox's three are created first, OBI only once the subject runs.
    assert docker.calls[1:4] == [c.argv for c in plan.sandbox]
    assert docker.timeouts[find(docker, "docker", "exec", subject, "cat", obi.GATE_EXIT)] == 30
    assert result.exit_code == 0
    assert not result.timed_out
    assert result.sidecar_log == f"level=INFO {obi.READY_LOG}\n".encode()
    assert docker.commands()[-4:] == ["ps", "rm", "network ls", "network rm"]


def test_obi_lingers_before_it_is_stopped(plan: Plan) -> None:
    assert plan.obi is not None
    docker = obi_docker(plan)
    slept: list[float] = []
    execute.execute(plan, docker, timeout_seconds=30, sleep=slept.append)
    assert slept == [obi.LINGER_SECONDS]


def test_timeout_stops_obi_then_kills_the_subject(plan: Plan) -> None:
    assert plan.obi is not None
    gate = ("docker", "exec", plan.subject.name, "cat")
    docker = obi_docker(plan, {gate: times_out()})
    result = run(plan, docker)
    assert result.timed_out
    stop = find(docker, "docker", "stop", f"--time={obi.STOP_SECONDS}", plan.obi.name)
    kill = find(docker, "docker", "kill", plan.subject.name)
    assert stop < kill
    assert ("docker", "kill", "--signal=SIGUSR2", plan.subject.name) not in docker.calls


def test_obi_that_never_attaches_fails_the_run(plan: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    assert plan.obi is not None
    monkeypatch.setattr(obi, "READY_SECONDS", 0)
    nothing = Result(0, b"", b"level=INFO starting\n")
    running = Result(0, b"running\n", b"")
    docker = obi_docker(
        plan,
        {
            ("docker", "logs", plan.obi.name): lambda argv: nothing,
            ("docker", "inspect", "--format={{.State.Status}}"): lambda argv: running,
        },
    )
    with pytest.raises(RunnerError, match="did not instrument the subject in time"):
        run(plan, docker)
    assert ("docker", "kill", "--signal=SIGUSR1", plan.subject.name) not in docker.calls
    assert docker.commands()[-4:] == ["ps", "rm", "network ls", "network rm"]


def test_obi_that_stops_while_starting_fails_at_once(plan: Plan) -> None:
    assert plan.obi is not None
    nothing = Result(0, b"", b"level=ERROR no BPF\n")
    exited = Result(0, b"exited\n", b"")
    docker = obi_docker(
        plan,
        {
            ("docker", "logs", plan.obi.name): lambda argv: nothing,
            ("docker", "inspect", "--format={{.State.Status}}"): lambda argv: exited,
        },
    )
    with pytest.raises(RunnerError, match="stopped while OBI was starting:\nlevel=ERROR no BPF"):
        run(plan, docker)


def test_unclean_obi_shutdown_is_an_error(plan: Plan) -> None:
    assert plan.obi is not None
    wait = ("docker", "wait", plan.obi.name)
    docker = obi_docker(plan, {wait: lambda argv: Result(0, b"2\n", b"")})
    with pytest.raises(RunnerError, match=r"OBI did not shut down cleanly \(exit 2\)"):
        run(plan, docker)


def test_a_failed_gate_fails_the_run(plan: Plan) -> None:
    gate = ("docker", "exec", plan.subject.name, "cat")
    docker = obi_docker(plan, {gate: fail()})
    with pytest.raises(RunnerError, match="docker exec"):
        run(plan, docker)


# --- a whole run ----------------------------------------------------------------------------


def _inspect(argv: Sequence[str]) -> Result:
    info = [
        {
            "Id": IMAGE_ID,
            "Os": "linux",
            "Architecture": "arm64",
            "Config": {"Entrypoint": list(COMMAND), "Cmd": None},
        }
    ]
    return Result(0, json.dumps(info).encode(), b"")


def test_full_run_records_the_sidecar(tmp_path: Path) -> None:
    script = script_sha256(load_scenario("chat.basic", 1))
    ready = {"script_sha256": script, "mock_version": canitrace.__version__}
    obi_log = f"level=INFO {obi.READY_LOG}\n".encode()
    name = f"canitrace-{RUN_ID}-obi"
    docker = FakeDocker(
        {
            ("docker", "image", "inspect"): _inspect,
            ("docker", "exec"): lambda argv: Result(0, json.dumps(ready).encode(), b""),
            ("docker", "logs", name): lambda argv: Result(0, b"", obi_log),
        }
    )
    spec = make_spec(layer_id="OBI", layer_config={})
    outcome = execute.run(spec, tmp_path, docker=docker, harness=Harness("0", "d" * 40, False))

    manifest = outcome.manifest
    assert validate(manifest) == "run-manifest"
    sidecar = manifest["layer"]["sidecar"]
    assert sidecar["name"] == "obi"
    assert sidecar["image"] == OBI_IMAGE
    assert sidecar["config"] == obi_config(spec)
    assert sidecar["capabilities"] == list(obi.CAPABILITIES)
    paths = {a["path"]: a for a in outcome.index["artifacts"]}
    assert paths[evidence.SIDECAR_LOG_FILE]["kind"] == "sidecar-log"
    assert (outcome.run_dir / evidence.SIDECAR_LOG_FILE).read_bytes() == obi_log
    # The config OBI was given is the one the manifest records, from a file that is gone again.
    config_mount = next(a for c in docker.calls for a in c if "dst=/etc/obi/config.yaml" in a)
    assert not Path(config_mount.split("src=")[1].split(",")[0]).exists()
    # The subject was started behind the gate with the image's own command.
    create = next(c for c in docker.calls if c[:2] == ("docker", "create") and "-c" in c)
    assert create[-2:] == COMMAND


def test_other_layers_have_no_sidecar(tmp_path: Path) -> None:
    script = script_sha256(load_scenario("chat.basic", 1))
    ready = {"script_sha256": script, "mock_version": canitrace.__version__}
    docker = FakeDocker(
        {("docker", "exec"): lambda argv: Result(0, json.dumps(ready).encode(), b"")}
    )
    outcome = execute.run(
        make_spec(), tmp_path, docker=docker, harness=Harness("0", "d" * 40, False)
    )
    assert "sidecar" not in outcome.manifest["layer"]
    assert evidence.SIDECAR_LOG_FILE not in {a["path"] for a in outcome.index["artifacts"]}
    assert not [c for c in docker.calls if "ebpf-instrument" in " ".join(c)]


def test_the_manifest_refuses_a_sidecar_image_without_digest() -> None:
    spec = make_spec(layer_id="OBI", layer_config={})
    image = evidence.SubjectImage(IMAGE_ID, "linux", "amd64")
    with pytest.raises(DocumentError):
        evidence.build_manifest(
            spec,
            created_at="2026-12-08T09:00:00Z",
            harness=Harness("0", "d" * 40, False),
            image=image,
            mock_version="0.0.0",
            script_sha256="0" * 64,
            lock_sha256="0" * 64,
            sidecar={"name": "obi", "image": "otel/ebpf-instrument:v1.0.0", "config": {}},
        )
