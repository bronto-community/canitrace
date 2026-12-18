"""Run one plan with the docker CLI and collect its evidence (ADR-0012).

Docker is driven through a ``Docker`` callable that takes a full argv (runner.dockercli), so
tests can replace it. Every container and the network carry the label ``canitrace.run_id=<run
id>`` and the owner labels of this process, and cleanup removes everything with that label
whatever happened before. What a killed process leaves behind, the next run sweeps away
(runner.sweep).
"""

import contextlib
import hashlib
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, cast

import canitrace
from canitrace.documents import canonical_json
from canitrace.mock.openai_chat import script_sha256
from canitrace.rubric import load_scenario
from canitrace.runner import evidence, obi, sweep
from canitrace.runner.dockercli import (
    COMMAND_SECONDS,
    Docker,
    DockerTimeout,
    KeyedLocks,
    Result,
    RunnerError,
    subprocess_docker,
)
from canitrace.runner.dockercli import ok as _ok
from canitrace.runner.plan import (
    HEALTH_PORT,
    LABEL,
    MOCK_READY_FILE,
    STOP_SECONDS,
    WRITABLE_FILES,
    Inputs,
    ObiInputs,
    Plan,
    PlanError,
    RunSpec,
    collector_config,
    make_plan,
    obi_config,
    pinned_images,
    spec_problems,
)

__all__ = [
    "COMMAND_SECONDS",
    "IMAGE_LOCKS",
    "Docker",
    "DockerTimeout",
    "Execution",
    "Outcome",
    "Result",
    "RunnerError",
    "cleanup",
    "execute",
    "harness_info",
    "run",
    "signals_interrupt",
    "subprocess_docker",
]

CLEANUP_SECONDS = 60
"""Per docker command of the teardown, so an interrupted run exits in bounded time."""
BUILD_SECONDS = 900
READY_SECONDS = 60
READY_CHECK_SECONDS = 10
"""Per readiness check; one that takes longer counts as not ready, until READY_SECONDS."""
IMAGE_LOCKS = KeyedLocks()
"""Measurements running at once (``canitrace.measure --jobs``) pull or build an image they share
one at a time: the first makes it, the others then find it."""
SRC_ROOT = Path(canitrace.__file__).resolve().parent.parent
MOCK_IMAGE_DIR = Path(__file__).resolve().parent / "mock_image"

READY_CHECK = f"""\
import json, urllib.request
with open({MOCK_READY_FILE!r}) as f:
    ready = json.load(f)
urllib.request.urlopen("http://collector:{HEALTH_PORT}/", timeout=2).read()
print(json.dumps(ready))
"""
"""Run inside the mock: succeeds once the mock's ready file exists and the collector's
health_check extension answers, which it does only after every pipeline has started."""


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Execution:
    exit_code: int
    timed_out: bool
    stdout: bytes
    stderr: bytes
    filesystem_diff: bytes
    sidecar_log: bytes | None = None
    """The OBI sidecar's console output, for layer OBI."""


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


@contextlib.contextmanager
def signals_interrupt() -> Generator[None]:
    """SIGTERM and SIGHUP (a cancelled CI job, a supervisor, a closed terminal) take the Ctrl-C
    path: they raise KeyboardInterrupt, so every context manager and the run's cleanup run before
    the process exits. A SIGINT that was ignored when the process started (a background job) is
    turned back on for the same reason. For the command-line entry points."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    wanted = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, _interrupt) for sig in wanted}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


@contextlib.contextmanager
def _signals_ignored() -> Generator[None]:
    """Let cleanup finish even if Ctrl-C is pressed again or SIGTERM arrives."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    ignored = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in ignored}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def cleanup(docker: Docker, run_id: str) -> list[str]:
    """Remove every container and network labelled with ``run_id``. Returns problems.

    Idempotent, and bounded in time: each docker command gets CLEANUP_SECONDS."""
    problems: list[str] = []
    label = f"--filter=label={LABEL}={run_id}"
    for listing, remove in (
        (["docker", "ps", "--all", "--quiet", label], ["docker", "rm", "--force", "--volumes"]),
        (["docker", "network", "ls", "--quiet", label], ["docker", "network", "rm"]),
    ):
        try:
            ids = _ok(docker, listing, CLEANUP_SECONDS).stdout.decode().split()
            if ids:
                _ok(docker, [*remove, *ids], CLEANUP_SECONDS)
        except (RunnerError, DockerTimeout) as error:
            problems.append(str(error) or type(error).__name__)
    return problems


def _wait_ready(
    docker: Docker, plan: Plan, deadline_seconds: float, sleep: Callable[[float], None]
) -> dict[str, Any]:
    deadline = time.monotonic() + deadline_seconds
    while True:
        check = ["docker", "exec", plan.mock.name, "python", "-c", READY_CHECK]
        try:
            result = docker(check, timeout=READY_CHECK_SECONDS)
        except DockerTimeout:
            # A busy daemon can take longer than that to start an exec; not ready yet.
            result = Result(124, b"", b"docker exec timed out")
        if result.code == 0:
            return cast(dict[str, Any], json.loads(result.stdout))
        states = _ok(
            docker,
            [
                "docker",
                "inspect",
                "--format={{.Name}} {{.State.Status}}",
                plan.mock.name,
                plan.collector.name,
            ],
        )
        stopped = [
            line for line in states.stdout.decode().splitlines() if not line.endswith(" running")
        ]
        if stopped:
            raise RunnerError(f"a sandbox container stopped while starting: {stopped}")
        if time.monotonic() > deadline:
            raise RunnerError(
                "the mock or the collector did not become ready: "
                + result.stderr.decode("utf-8", "replace").strip()[-500:]
            )
        sleep(0.25)


def _stop(docker: Docker, name: str) -> None:
    """SIGTERM, wait for a clean exit (the collector flushes its files here)."""
    _ok(docker, ["docker", "stop", f"--time={STOP_SECONDS}", name], timeout=STOP_SECONDS + 30)
    code = int(_ok(docker, ["docker", "wait", name]).stdout.strip())
    if code != 0:
        logs = docker(["docker", "logs", "--tail=20", name], timeout=COMMAND_SECONDS)
        tail = (logs.stdout + logs.stderr).decode("utf-8", "replace")
        raise RunnerError(f"{name} did not shut down cleanly (exit {code}): {tail}")


def _execute(
    plan: Plan,
    docker: Docker,
    timeout_seconds: int,
    check_ready: Callable[[dict[str, Any]], None],
    ready_seconds: float,
    sleep: Callable[[float], None],
) -> Execution:
    _ok(docker, plan.network_argv)
    for container in plan.containers:
        _ok(docker, container.argv)
    _ok(docker, ["docker", "start", plan.mock.name, plan.collector.name])
    check_ready(_wait_ready(docker, plan, ready_seconds, sleep))

    subject = plan.subject.name
    _ok(docker, ["docker", "start", subject])
    timed_out = False
    try:
        waited = _ok(docker, ["docker", "wait", subject], timeout=timeout_seconds)
    except DockerTimeout:
        timed_out = True
        docker(["docker", "kill", subject], timeout=COMMAND_SECONDS)  # it may just have exited
        waited = _ok(docker, ["docker", "wait", subject])
    exit_code = int(waited.stdout.strip())
    logs = _ok(docker, ["docker", "logs", subject])
    diff = _ok(docker, ["docker", "diff", subject])

    _stop(docker, plan.collector.name)
    _stop(docker, plan.mock.name)
    return Execution(exit_code, timed_out, logs.stdout, logs.stderr, diff.stdout)


def _logs(docker: Docker, name: str) -> bytes:
    """A container's stdout and stderr together, as one log (OBI logs to stderr)."""
    result = _ok(docker, ["docker", "logs", name])
    return result.stdout + result.stderr


def _state(docker: Docker, name: str) -> str:
    return _ok(docker, ["docker", "inspect", "--format={{.State.Status}}", name]).stdout.decode()


def _wait_obi(
    docker: Docker,
    sidecar: str,
    subject: str,
    deadline_seconds: float,
    sleep: Callable[[float], None],
) -> None:
    """Until OBI logs that its tracer reads events for the subject's processes (obi.READY_LOG).

    Fails at once if OBI or the subject stops, and after ``deadline_seconds``.
    """
    deadline = time.monotonic() + deadline_seconds
    while True:
        log = _logs(docker, sidecar)
        if obi.READY_LOG.encode() in log:
            return
        tail = log.decode("utf-8", "replace")[-4000:]
        for name in (sidecar, subject):
            if _state(docker, name).strip() != "running":
                raise RunnerError(f"{name} stopped while OBI was starting:\n{tail}")
        if time.monotonic() > deadline:
            raise RunnerError(f"OBI did not instrument the subject in time:\n{tail}")
        sleep(0.5)


def _execute_obi(
    plan: Plan,
    docker: Docker,
    timeout_seconds: int,
    check_ready: Callable[[dict[str, Any]], None],
    ready_seconds: float,
    sleep: Callable[[float], None],
) -> Execution:
    """Layer OBI (ADR-0021): the subject starts behind its gate, OBI joins its PID namespace and
    attaches, the runner lets the driver go, waits for it through the gate, keeps OBI running
    for obi.LINGER_SECONDS so its metrics are exported, stops OBI, then releases the subject."""
    sidecar = plan.obi
    if sidecar is None:
        raise RunnerError("a plan without the OBI sidecar")
    _ok(docker, plan.network_argv)
    for container in plan.sandbox:
        _ok(docker, container.argv)
    _ok(docker, ["docker", "start", plan.mock.name, plan.collector.name])
    check_ready(_wait_ready(docker, plan, ready_seconds, sleep))

    subject = plan.subject.name
    _ok(docker, ["docker", "start", subject])
    _ok(docker, sidecar.argv)
    _ok(docker, ["docker", "start", sidecar.name])
    _wait_obi(docker, sidecar.name, subject, obi.READY_SECONDS, sleep)

    _ok(docker, ["docker", "kill", f"--signal={obi.GO_SIGNAL}", subject])
    timed_out = False
    try:
        _ok(docker, ["docker", "exec", subject, "cat", obi.GATE_EXIT], timeout=timeout_seconds)
    except DockerTimeout:
        timed_out = True
    else:
        sleep(obi.LINGER_SECONDS)

    stop = ["docker", "stop", f"--time={obi.STOP_SECONDS}", sidecar.name]
    _ok(docker, stop, timeout=obi.STOP_SECONDS + 30)
    obi_code = int(_ok(docker, ["docker", "wait", sidecar.name]).stdout.strip())
    sidecar_log = _logs(docker, sidecar.name)
    if timed_out:
        docker(["docker", "kill", subject], timeout=COMMAND_SECONDS)  # it may just have exited
    else:
        _ok(docker, ["docker", "kill", f"--signal={obi.RELEASE_SIGNAL}", subject])
    exit_code = int(_ok(docker, ["docker", "wait", subject]).stdout.strip())
    logs = _ok(docker, ["docker", "logs", subject])
    diff = _ok(docker, ["docker", "diff", subject])

    _stop(docker, plan.collector.name)
    _stop(docker, plan.mock.name)
    if obi_code != 0:
        tail = sidecar_log.decode("utf-8", "replace")[-2000:]
        raise RunnerError(f"OBI did not shut down cleanly (exit {obi_code}): {tail}")
    return Execution(
        exit_code, timed_out, logs.stdout, logs.stderr, diff.stdout, sidecar_log=sidecar_log
    )


def execute(
    plan: Plan,
    docker: Docker,
    *,
    timeout_seconds: int,
    check_ready: Callable[[dict[str, Any]], None] = lambda ready: None,
    ready_seconds: float = READY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> Execution:
    """Create, start, wait, capture, stop, and always remove everything the plan created."""
    steps = _execute if plan.obi is None else _execute_obi
    try:
        execution = steps(plan, docker, timeout_seconds, check_ready, ready_seconds, sleep)
    except BaseException:
        with _signals_ignored():
            problems = cleanup(docker, plan.run_id)
        for problem in problems:
            print(f"canitrace: cleanup of run {plan.run_id}: {problem}", file=sys.stderr)
        raise
    with _signals_ignored():
        problems = cleanup(docker, plan.run_id)
    if problems:
        raise RunnerError(f"cleanup of run {plan.run_id} failed: {problems}")
    return execution


def inspect_image(docker: Docker, reference: str) -> evidence.SubjectImage:
    result = docker(["docker", "image", "inspect", reference], timeout=COMMAND_SECONDS)
    if result.code != 0:
        raise RunnerError(f"no local image {reference!r}; build or pull it first")
    info = cast(list[dict[str, Any]], json.loads(result.stdout))[0]
    config = cast(dict[str, Any], info.get("Config") or {})
    command = (*(config.get("Entrypoint") or ()), *(config.get("Cmd") or ()))
    return evidence.SubjectImage(
        id=info["Id"], os=info["Os"], arch=info["Architecture"], command=command
    )


def ensure_pinned_image(docker: Docker, key: str) -> str:
    """The pinned image ``key``, pulled by digest unless it is there. Returns its reference."""
    reference = pinned_images()[key].reference
    with IMAGE_LOCKS.hold(reference):
        if docker(["docker", "image", "inspect", reference], timeout=COMMAND_SECONDS).code != 0:
            _ok(docker, ["docker", "pull", "--quiet", reference], timeout=BUILD_SECONDS)
    return reference


def ensure_collector_image(docker: Docker) -> str:
    return ensure_pinned_image(docker, "collector")


def mock_image_tag() -> str:
    """A tag that changes whenever anything the mock image is built from changes."""
    hasher = hashlib.sha256()
    for part in (
        canitrace.__version__.encode(),
        pinned_images()["python"].reference.encode(),
        (MOCK_IMAGE_DIR / "Dockerfile").read_bytes(),
        (MOCK_IMAGE_DIR / "requirements.txt").read_bytes(),
    ):
        hasher.update(hashlib.sha256(part).digest())
    return f"canitrace-mock:{canitrace.__version__}-{hasher.hexdigest()[:16]}"


def ensure_mock_image(docker: Docker) -> str:
    tag = mock_image_tag()
    with IMAGE_LOCKS.hold(tag):
        if docker(["docker", "image", "inspect", tag], timeout=COMMAND_SECONDS).code != 0:
            _ok(
                docker,
                [
                    "docker",
                    "build",
                    "--quiet",
                    "--load",
                    "--label=canitrace.role=mock-image",
                    f"--build-arg=PYTHON_IMAGE={pinned_images()['python'].reference}",
                    f"--build-arg=CANITRACE_VERSION={canitrace.__version__}",
                    f"--tag={tag}",
                    str(MOCK_IMAGE_DIR),
                ],
                timeout=BUILD_SECONDS,
            )
    return tag


def harness_info(root: Path = SRC_ROOT) -> evidence.Harness:
    """The harness version, and the commit of the checkout it runs from."""
    git = shutil.which("git")
    if git is None:
        raise RunnerError("git is needed to stamp the harness commit")

    def run_git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603 (fixed argument list, no shell)
            [git, "-C", str(root), *args], capture_output=True, check=False, text=True
        )
        if done.returncode != 0:
            raise RunnerError(f"the harness must run from a git checkout: {done.stderr.strip()}")
        return done.stdout

    commit = run_git("rev-parse", "HEAD").strip()
    dirty = bool(run_git("status", "--porcelain").strip())
    return evidence.Harness(canitrace.__version__, commit, dirty)


@dataclass(frozen=True)
class Outcome:
    run_dir: Path
    manifest: dict[str, Any]
    index: dict[str, Any]
    execution: Execution


def _expect_ready(script: str) -> Callable[[dict[str, Any]], None]:
    def check(ready: dict[str, Any]) -> None:
        expected = {"script_sha256": script, "mock_version": canitrace.__version__}
        found = {key: ready.get(key) for key in expected}
        if found != expected:
            raise RunnerError(f"the mock serves something else: {found} != {expected}")

    return check


def _sweep_leftovers(docker: Docker) -> None:
    """Before a run: remove the sandboxes of runs whose process is gone. Never fails the run."""
    try:
        found = sweep.sweep(docker)
    except (RunnerError, DockerTimeout) as error:
        print(f"canitrace: sweeping leftover sandboxes failed: {error}", file=sys.stderr)
        return
    for verdict in found.verdicts:
        if verdict.remove:
            print(f"canitrace: {sweep.describe(verdict, dry_run=False)}", file=sys.stderr)
    for problem in found.problems:
        print(f"canitrace: sweeping leftover sandboxes: {problem}", file=sys.stderr)


def run(
    spec: RunSpec,
    out_dir: Path,
    *,
    docker: Docker = subprocess_docker,
    harness: evidence.Harness | None = None,
    now: Callable[[], str] = utc_now,
    ready_seconds: float = READY_SECONDS,
) -> Outcome:
    """One complete run: manifest first, then the sandbox, then the evidence index.

    The run directory ``out_dir/<run_id>`` must not exist. If the sandbox fails, the manifest
    stays and no evidence index is written: a run without an index is not evidence.
    """
    problems = spec_problems(spec)
    if problems:
        raise PlanError(problems)
    run_dir = out_dir.resolve() / spec.run_id
    if run_dir.exists():
        raise RunnerError(f"{run_dir} already exists")
    lock_name = spec.lock_path.name
    lock_bytes = spec.lock_path.read_bytes()
    scenario = load_scenario(spec.scenario_id, spec.scenario_version, spec.scenario_api)
    script = script_sha256(scenario)
    image = inspect_image(docker, spec.image)
    _sweep_leftovers(docker)
    harness = harness or harness_info()
    with_obi = spec.layer_id == obi.LAYER
    sidecar: dict[str, Any] | None = None
    if with_obi:
        sidecar = {
            "name": "obi",
            "image": ensure_pinned_image(docker, obi.IMAGE_KEY),
            "config": obi_config(spec),
            "capabilities": list(obi.CAPABILITIES),
        }
    manifest = evidence.build_manifest(
        spec,
        created_at=now(),
        harness=harness,
        image=image,
        mock_version=canitrace.__version__,
        script_sha256=script,
        lock_sha256=hashlib.sha256(lock_bytes).hexdigest(),
        sidecar=sidecar,
    )
    entries = evidence.run_entries(lock_name, sidecar=with_obi)
    collector_image = ensure_collector_image(docker)
    mock_image = ensure_mock_image(docker)

    run_dir.mkdir(parents=True)
    evidence.write_document(run_dir / evidence.MANIFEST_FILE, manifest)
    # Sandbox containers run as an unprivileged user that does not own these files, so they are
    # created here, world-writable, and bind-mounted one by one; nothing else of the host is.
    for name in WRITABLE_FILES:
        (run_dir / name).touch(exist_ok=False)
        (run_dir / name).chmod(0o666)

    with tempfile.TemporaryDirectory(prefix="canitrace-") as tmp:
        config = Path(tmp) / "collector.yaml"
        config.write_bytes(canonical_json(collector_config()))  # JSON is valid YAML
        config.chmod(0o644)
        obi_inputs = None
        if sidecar is not None:
            obi_file = Path(tmp) / "obi.yaml"
            obi_file.write_bytes(canonical_json(sidecar["config"]))
            obi_file.chmod(0o644)
            obi_inputs = ObiInputs(sidecar["image"], obi_file, image.command)
        plan = make_plan(
            spec,
            Inputs(
                subject_image_id=image.id,
                mock_image=mock_image,
                collector_image=collector_image,
                src_dir=SRC_ROOT,
                run_dir=run_dir,
                collector_config=config,
                obi=obi_inputs,
                owner_labels=sweep.owner_labels(),
            ),
        )
        started_at = now()
        execution = execute(
            plan,
            docker,
            timeout_seconds=spec.timeout_seconds,
            check_ready=_expect_ready(script),
            ready_seconds=ready_seconds,
        )
        finished_at = now()

    for name in WRITABLE_FILES:
        (run_dir / name).chmod(0o644)
    (run_dir / evidence.STDOUT_FILE).write_bytes(execution.stdout)
    (run_dir / evidence.STDERR_FILE).write_bytes(execution.stderr)
    (run_dir / evidence.DIFF_FILE).write_bytes(execution.filesystem_diff)
    if with_obi:
        (run_dir / evidence.SIDECAR_LOG_FILE).write_bytes(execution.sidecar_log or b"")
    (run_dir / evidence.LOCK_DIR).mkdir()
    (run_dir / evidence.LOCK_DIR / lock_name).write_bytes(lock_bytes)
    index = evidence.build_index(
        run_dir,
        entries,
        manifest=manifest,
        started_at=started_at,
        finished_at=finished_at,
        exit_code=execution.exit_code,
        timed_out=execution.timed_out,
    )
    evidence.write_document(run_dir / evidence.INDEX_FILE, index)
    return Outcome(run_dir, manifest, index, execution)
