"""Phase A of an eval attempt: the agent changes a copy of the test repository (ADR-0030).

One attempt is one internal network with four containers and one egress network:

- **agent**: the agent image (``agent_image/``) with the workspace, a fresh copy of the test
  repository at its base commit, bind-mounted writable at ``/workspace``, its transcript and
  stderr as evidence files, and the site's CA certificate. Policy role ``agent``.
- **proxy**: ``canitrace.eval.proxy`` in the mock image, the only container also joined to the
  egress network. It holds the key, the site build and the allow-list. Role ``proxy``.
- **mock** and **collector**: as in a measurement, so an agent that runs the application to
  check its work sees it answer and export, as against a local mock and collector. The mock
  answers up to ``MOCK_CALLS`` calls.

The plan is plain data, every argv checked against ``runner.policy`` before anything runs;
``execute`` runs it with the same docker callable the runner uses, so tests replace it. Every
container and both networks carry the attempt's ``canitrace.run_id`` label and the owner labels,
so the runner's cleanup and sweep remove them whatever happens.
"""

import json
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from canitrace.documents import canonical_json
from canitrace.eval import proxy as eval_proxy
from canitrace.eval.agents import Agent, Limits, app_environment
from canitrace.eval.repos import EvalRepo
from canitrace.rubric import load_scenario, scenario_versions
from canitrace.runner import policy
from canitrace.runner.dockercli import Docker, DockerTimeout, RunnerError
from canitrace.runner.dockercli import ok as _ok
from canitrace.runner.execute import READY_CHECK, cleanup
from canitrace.runner.plan import (
    JOURNAL_FILE,
    LABEL,
    MOCK_PORT,
    MOCK_READY_FILE,
    OTLP_FILES,
    OTLP_HTTP_PORT,
    PlanError,
    _provider_wiring,  # pyright: ignore[reportPrivateUsage]
    collector_config,
    mock_aliases,
)

EVIDENCE = "/evidence"
TRANSCRIPT_FILE = "transcript.jsonl"
AGENT_STDERR_FILE = "agent-stderr.txt"
LEDGER_FILE = "proxy-ledger.jsonl"
CA_FILE = "site-ca.pem"
AGENT_FILES = (TRANSCRIPT_FILE, AGENT_STDERR_FILE)
PROXY_FILES = (LEDGER_FILE, CA_FILE)
SANDBOX_FILES = (*OTLP_FILES.values(), JOURNAL_FILE)
CA_IN_AGENT = "/etc/canitrace/site-ca.pem"
SRC_IN_PROXY = "/opt/canitrace/src"
TOOLS_IN_PROXY = "/opt/canitrace/tools"
SITE_IN_PROXY = "/opt/canitrace/site"
CONFIG_IN_PROXY = "/run/canitrace/proxy.json"
KEY_IN_PROXY = "/run/canitrace/secrets.env"
COLLECTOR_CONFIG = "/etc/canitrace/collector.yaml"
PROXY_ALIAS = "proxy"
PROXY_URL = f"http://{PROXY_ALIAS}:{eval_proxy.HTTP_PORT}"
MOCK_CALLS = 100
READY_SECONDS = 90
STOP_SECONDS = 20
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Developer",
    "GIT_AUTHOR_EMAIL": "developer@example.invalid",
    "GIT_COMMITTER_NAME": "Developer",
    "GIT_COMMITTER_EMAIL": "developer@example.invalid",
    "GIT_AUTHOR_DATE": "2026-12-01T09:00:00Z",
    "GIT_COMMITTER_DATE": "2026-12-01T09:00:00Z",
}
"""The base commit is the same for every attempt of a repository version."""


@dataclass(frozen=True)
class Inputs:
    """Host-specific values the plan needs, resolved by ``run_attempt``."""

    attempt_id: str
    agent_image: str
    mock_image: str
    collector_image: str
    src_dir: Path
    tools_dir: Path
    site_dir: Path
    workspace: Path
    evidence_dir: Path
    proxy_config: Path
    collector_config: Path
    key_file: Path | None
    """The key file, mounted into the proxy; None when the key is in the caller's environment."""
    owner_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class Container:
    role: str
    name: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    attempt_id: str
    network: str
    egress: str
    network_argv: tuple[str, ...]
    egress_argv: tuple[str, ...]
    connect_argv: tuple[str, ...]
    mock: Container
    collector: Container
    proxy: Container
    agent: Container

    @property
    def containers(self) -> tuple[Container, ...]:
        return (self.mock, self.collector, self.proxy, self.agent)

    @property
    def label(self) -> str:
        return f"{LABEL}={self.attempt_id}"


def _base(role: str, name: str, label: str, network: str, owner: Sequence[str]) -> list[str]:
    return [
        "docker",
        "create",
        f"--name={name}",
        f"--label={label}",
        f"--label=canitrace.role={role}",
        *(f"--label={item}" for item in owner),
        f"--hostname={role}",
        *policy.hardening(role, network),
        *policy.privileges(role, network),
    ]


def mount(src: Path, dst: str, *, readonly: bool = False) -> str:
    text = str(src)
    if not src.is_absolute() or any(c in text for c in ',"\n'):
        raise PlanError([f"mount source must be absolute without commas or quotes: {text}"])
    return f"--mount=type=bind,src={text},dst={dst}" + (",readonly" if readonly else "")


def phase_a_scenario(repo: EvalRepo) -> tuple[str, int, str, str]:
    """The scenario the phase A mock plays: chat.basic of the first subject's API. Returns the
    id, version, API and request model."""
    subject = repo.subjects[0].subject
    scenario = "chat.basic" if "chat.basic" in repo.scenarios else repo.scenarios[0]
    version = scenario_versions()[scenario]
    truth = load_scenario(scenario, version, subject.api)["truth"]
    return scenario, version, subject.api, str(truth["request_model"])


def agent_env(repo: EvalRepo, agent: Agent, token: str, runtime: str) -> list[tuple[str, str]]:
    """The agent container's environment: the application's wiring (the mock, the collector,
    the model setting), the proxy for package registries and the site, and the agent's own
    settings (its endpoint is the proxy, its key the attempt's token)."""
    _, _, api, model = phase_a_scenario(repo)
    wiring: list[tuple[str, str]] = [
        *_provider_wiring(api),
        ("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://collector:{OTLP_HTTP_PORT}"),
        *((item.model_env, model) for item in repo.subjects),
    ]
    own = agent.environment(PROXY_URL, token)
    app = app_environment(wiring, own)
    no_proxy = ",".join(sorted({PROXY_ALIAS, "collector", *mock_aliases(api)}))
    env = {
        **app,
        **own,
        "APP_ENV_NAMES": " ".join(sorted(own)),
        "HOME": policy.AGENT_HOME,
        "HTTPS_PROXY": PROXY_URL,
        "HTTP_PROXY": PROXY_URL,
        "https_proxy": PROXY_URL,
        "http_proxy": PROXY_URL,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if runtime == "java":
        hosts = no_proxy.replace(",", "|")
        env["JAVA_TOOL_OPTIONS"] = (
            f"-Dhttps.proxyHost={PROXY_ALIAS} -Dhttps.proxyPort={eval_proxy.HTTP_PORT} "
            f"-Dhttp.proxyHost={PROXY_ALIAS} -Dhttp.proxyPort={eval_proxy.HTTP_PORT} "
            f"-Dhttp.nonProxyHosts={hosts}"
        )
        env["GRADLE_USER_HOME"] = f"{policy.AGENT_HOME}/.gradle"
    return sorted(env.items())


def make_plan(
    repo: EvalRepo, agent: Agent, prompt: str, limits: Limits, token: str, inputs: Inputs
) -> Plan:
    """Every argv of the attempt, checked against the policy. Raises PlanError."""
    attempt = inputs.attempt_id
    network = f"canitrace-eval-{attempt}"
    egress = f"{network}-egress"
    label = f"{LABEL}={attempt}"
    owner = inputs.owner_labels
    scenario, version, api, _ = phase_a_scenario(repo)
    evidence = inputs.evidence_dir

    network_argv = (
        "docker", "network", "create", "--internal", "--driver=bridge", f"--label={label}",
        *(f"--label={item}" for item in owner), network,
    )  # fmt: skip
    egress_argv = (
        "docker", "network", "create", "--driver=bridge", f"--label={label}",
        "--label=canitrace.role=eval-egress", *(f"--label={item}" for item in owner), egress,
    )  # fmt: skip

    mock_name = f"{network}-mock"
    mock = Container(
        "mock",
        mock_name,
        (
            *_base("mock", mock_name, label, network, owner),
            *(f"--network-alias={alias}" for alias in mock_aliases(api)),
            mount(inputs.src_dir, "/opt/canitrace/src", readonly=True),
            mount(evidence / JOURNAL_FILE, f"{EVIDENCE}/{JOURNAL_FILE}"),
            "--env=PYTHONPATH=/opt/canitrace/src",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            inputs.mock_image,
            "python", "-m", "canitrace.mock", f"--scenario={scenario}", f"--version={version}",
            f"--api={api}", "--host=0.0.0.0", f"--port={MOCK_PORT}",
            f"--journal={EVIDENCE}/{JOURNAL_FILE}", f"--ready-file={MOCK_READY_FILE}",
            f"--calls={MOCK_CALLS}",
        ),
    )  # fmt: skip

    collector_name = f"{network}-collector"
    collector = Container(
        "collector",
        collector_name,
        (
            *_base("collector", collector_name, label, network, owner),
            "--network-alias=collector",
            mount(inputs.collector_config, COLLECTOR_CONFIG, readonly=True),
            *(mount(evidence / name, f"{EVIDENCE}/{name}") for name in OTLP_FILES.values()),
            inputs.collector_image,
            f"--config={COLLECTOR_CONFIG}",
        ),
    )

    proxy_name = f"{network}-proxy"
    key_mount = (
        [
            mount(inputs.key_file, KEY_IN_PROXY, readonly=True),
            f"--env=CANITRACE_SECRETS_FILE={KEY_IN_PROXY}",
        ]
        if inputs.key_file is not None
        else [f"--env={policy.KEY_ENV}"]
    )
    proxy = Container(
        "proxy",
        proxy_name,
        (
            *_base("proxy", proxy_name, label, network, owner),
            f"--network-alias={PROXY_ALIAS}",
            f"--network-alias={eval_proxy.SITE_HOST}",
            mount(inputs.src_dir, SRC_IN_PROXY, readonly=True),
            mount(inputs.tools_dir, TOOLS_IN_PROXY, readonly=True),
            mount(inputs.site_dir, SITE_IN_PROXY, readonly=True),
            mount(inputs.proxy_config, CONFIG_IN_PROXY, readonly=True),
            *key_mount,
            *(mount(evidence / name, f"{EVIDENCE}/{name}") for name in PROXY_FILES),
            f"--env=PYTHONPATH={SRC_IN_PROXY}:/opt/canitrace",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            inputs.mock_image,
            "python", "-m", "canitrace.eval.proxy", "serve", CONFIG_IN_PROXY,
        ),
    )  # fmt: skip

    agent_name = f"{network}-agent"
    agent_container = Container(
        "agent",
        agent_name,
        (
            *_base("agent", agent_name, label, network, owner),
            mount(inputs.workspace, policy.WORKSPACE),
            *(mount(evidence / name, f"{EVIDENCE}/{name}") for name in AGENT_FILES),
            mount(evidence / CA_FILE, CA_IN_AGENT, readonly=True),
            *(
                f"--env={name}={value}"
                for name, value in agent_env(repo, agent, token, repo.runtime)
            ),
            inputs.agent_image,
            *agent.command(prompt, limits),
        ),
    )

    connect_argv = ("docker", "network", "connect", egress, proxy_name)
    plan = Plan(
        attempt, network, egress, network_argv, egress_argv, connect_argv,
        mock, collector, proxy, agent_container,
    )  # fmt: skip
    problems = policy.network_violations(network_argv, label)
    problems += policy.egress_network_violations(egress_argv, label)
    problems += policy.connect_violations(connect_argv, egress, proxy_name)
    for container in plan.containers:
        problems += [
            f"{container.role}: {p}"
            for p in policy.violations(container.argv, container.role, network)
        ]
    if problems:
        raise PlanError(problems)
    return plan


def proxy_config(token: str, runtime: str, upstream: str, limits: Limits) -> dict[str, Any]:
    return {
        "token": token,
        "upstream": upstream,
        "runtime": runtime,
        "site_root": SITE_IN_PROXY,
        "ledger": f"{EVIDENCE}/{LEDGER_FILE}",
        "ca_out": f"{EVIDENCE}/{CA_FILE}",
        "token_limit": limits.tokens,
        "site_host": eval_proxy.SITE_HOST,
    }


def new_token() -> str:
    """The attempt's token for the proxy: random, used once, worthless outside the attempt."""
    return f"eval-attempt-{secrets.token_hex(24)}"


# --- the workspace -------------------------------------------------------------------------


# Git's automatic gc and maintenance run detached after a commit and write lock files under
# ``.git``; a copy of the workspace made meanwhile fails on a file that is gone (FileNotFoundError
# on ``objects/maintenance.lock``). They are off for these commands and in the workspace's config,
# so the later git commands of the attempt do not start them either.
NO_MAINTENANCE = ("-c", "gc.auto=0", "-c", "maintenance.auto=false")


def prepare_workspace(repo: EvalRepo, workspace: Path) -> str:
    """A fresh copy of ``repo/`` with one commit, as a developer's checkout. Returns the
    commit."""
    shutil.copytree(repo.repo, workspace)
    git = shutil.which("git")
    if git is None:
        raise RunnerError("git is needed to prepare the workspace")
    env = {**GIT_IDENTITY, "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(workspace)}

    def run_git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603 (fixed arguments, no shell)
            [git, "-C", str(workspace), "-c", "commit.gpgsign=false",
             "-c", "init.defaultBranch=main", *NO_MAINTENANCE, *args],
            capture_output=True, text=True, check=False, env=env,
        )  # fmt: skip
        if done.returncode != 0:
            raise RunnerError(f"git {args[0]} failed in the workspace: {done.stderr.strip()}")
        return done.stdout.strip()

    run_git("init", "--quiet")
    run_git("config", "gc.auto", "0")
    run_git("config", "maintenance.auto", "false")
    run_git("add", "--all")
    run_git("commit", "--quiet", "--message=Initial version")
    for path in [workspace, *workspace.rglob("*")]:
        if not path.is_symlink():
            path.chmod(
                path.stat().st_mode | 0o777 if path.is_dir() else path.stat().st_mode | 0o666
            )
    return run_git("rev-parse", "HEAD")


# --- running it ----------------------------------------------------------------------------


@dataclass(frozen=True)
class PhaseA:
    exit_code: int | None
    timed_out: bool
    wall_seconds: int
    transcript: bytes
    stderr: bytes
    ledger: bytes
    proxy_log: bytes
    problems: tuple[str, ...]
    """What went wrong around the agent (the proxy did not start, cleanup failed)."""


def _wait_ready(docker: Docker, plan: Plan, ca: Path, sleep: Callable[[float], None]) -> None:
    deadline = time.monotonic() + READY_SECONDS
    mock_ready = False
    while True:
        if not mock_ready:
            try:
                check = ["docker", "exec", plan.mock.name, "python", "-c", READY_CHECK]
                mock_ready = docker(check, timeout=15).code == 0
            except DockerTimeout:
                mock_ready = False
        if mock_ready and ca.stat().st_size > 0:
            return
        states = _ok(
            docker,
            ["docker", "inspect", "--format={{.Name}} {{.State.Status}}",
             plan.mock.name, plan.collector.name, plan.proxy.name],
        )  # fmt: skip
        stopped = [s for s in states.stdout.decode().splitlines() if not s.endswith(" running")]
        if stopped:
            raise RunnerError(f"a phase A container stopped while starting: {stopped}")
        if time.monotonic() > deadline:
            raise RunnerError("the proxy, the mock or the collector did not become ready")
        sleep(0.5)


def execute(
    plan: Plan,
    inputs: Inputs,
    limits: Limits,
    docker: Docker,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> PhaseA:
    """Create, start, wait for the agent (or kill it at the wall-clock limit), stop, clean up."""
    evidence = inputs.evidence_dir
    problems: list[str] = []
    exit_code: int | None = None
    timed_out = False
    started = clock()
    ended = started
    proxy_log = b""
    try:
        _ok(docker, plan.network_argv)
        _ok(docker, plan.egress_argv)
        for container in plan.containers:
            _ok(docker, container.argv)
        _ok(docker, plan.connect_argv)
        for container in (plan.mock, plan.collector, plan.proxy):
            _ok(docker, ["docker", "start", container.name])
        try:
            _wait_ready(docker, plan, evidence / CA_FILE, sleep)
        except RunnerError as error:
            problems.append(str(error))
            proxy_log = docker(["docker", "logs", plan.proxy.name], timeout=60).stderr[-4000:]
            raise
        _ok(docker, ["docker", "start", plan.agent.name])
        started = clock()
        try:
            waited = docker(["docker", "wait", plan.agent.name], timeout=limits.wall_seconds)
            exit_code = int(waited.stdout.strip() or -1)
        except DockerTimeout:
            timed_out = True
            docker(["docker", "kill", plan.agent.name], timeout=60)
            waited = docker(["docker", "wait", plan.agent.name], timeout=60)
            exit_code = int(waited.stdout.strip() or -1) if waited.code == 0 else None
        ended = clock()
        logs = docker(["docker", "logs", plan.proxy.name], timeout=60)
        proxy_log = (logs.stdout + logs.stderr)[-20000:]
        for container in (plan.proxy, plan.collector, plan.mock):
            docker(
                ["docker", "stop", f"--time={STOP_SECONDS}", container.name],
                timeout=STOP_SECONDS + 30,
            )
    except RunnerError as error:
        if str(error) not in problems:
            problems.append(str(error))
    finally:
        problems += cleanup(docker, plan.attempt_id)
    return PhaseA(
        exit_code=exit_code,
        timed_out=timed_out,
        wall_seconds=int(max(0.0, ended - started)),
        transcript=(evidence / TRANSCRIPT_FILE).read_bytes(),
        stderr=(evidence / AGENT_STDERR_FILE).read_bytes(),
        ledger=(evidence / LEDGER_FILE).read_bytes(),
        proxy_log=proxy_log,
        problems=tuple(problems),
    )


def write_inputs(
    directory: Path, token: str, runtime: str, upstream: str, limits: Limits
) -> tuple[Path, Path]:
    """The proxy's configuration and the collector's, as files the containers mount."""
    directory.mkdir(parents=True, exist_ok=True)
    proxy_file = directory / "proxy.json"
    proxy_file.write_text(json.dumps(proxy_config(token, runtime, upstream, limits)), "utf-8")
    collector_file = directory / "collector.yaml"
    collector_file.write_bytes(canonical_json(collector_config()))
    for path in (proxy_file, collector_file):
        path.chmod(0o644)
    return proxy_file, collector_file


def evidence_files(directory: Path) -> None:
    """Create the files containers write, world-writable, as the runner does (ADR-0012)."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in (*AGENT_FILES, *PROXY_FILES, *SANDBOX_FILES):
        (directory / name).touch(exist_ok=False)
        (directory / name).chmod(0o666)
