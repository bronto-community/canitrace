"""Find and remove the sandboxes of runs that are gone (ADR-0012, "Leftovers").

A run removes its own containers and network when it ends, also on Ctrl-C, SIGTERM and SIGHUP.
What a killed process (SIGKILL, a crash of the interpreter, a lost machine) leaves behind is
removed here: before every run, and by ``python -m canitrace.runner cleanup``.

Every container and network of a run carries ``canitrace.run_id`` and the labels of its owner,
the process that runs it: its host name, PID and start time. A run is gone when its owner is on
this host and that process no longer exists, or a different process now has its PID (the start
time differs). Resources without owner labels (an older harness) or from another host cannot be
judged that way; they count as gone only once they are older than ``STALE_SECONDS``, far longer
than any run can take. Anything without a ``canitrace.run_id`` label is never touched, and a run
whose owner is alive is never touched, however old.
"""

import json
import os
import re
import shutil
import socket
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from canitrace.runner.dockercli import Docker, DockerTimeout, RunnerError, ok
from canitrace.runner.plan import LABEL

OWNER_HOST = "canitrace.owner.host"
OWNER_PID = "canitrace.owner.pid"
OWNER_STARTED = "canitrace.owner.started"
STALE_SECONDS = 6 * 3600
"""A run is bounded by its timeout (at most an hour) plus a few bounded docker steps."""
LIST_SECONDS = 30
REMOVE_SECONDS = 60

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CREATED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)$")
_GONE = ("no such", "not found")


def process_started(pid: int) -> str | None:
    """When process ``pid`` started, as ``ps`` tells it, or None if ``ps`` cannot tell."""
    executable = shutil.which("ps")
    if executable is None or pid <= 0:
        return None
    try:
        done = subprocess.run(  # noqa: S603 (fixed argument list, no shell)
            [executable, "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    started = " ".join(done.stdout.split())
    return started if done.returncode == 0 and started else None


def owner_alive(pid: int, started: str | None) -> bool:
    """Whether the owner still runs. When in doubt, it does."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # it exists, as another user
    if started is None:
        return True
    now = process_started(pid)
    return now is None or now == started


def owner_labels() -> tuple[str, ...]:
    """The labels that tie a run's resources to this process."""
    pid = os.getpid()
    labels = [f"{OWNER_HOST}={socket.gethostname()}", f"{OWNER_PID}={pid}"]
    started = process_started(pid)
    if started is not None:
        labels.append(f"{OWNER_STARTED}={started}")
    return tuple(labels)


@dataclass(frozen=True)
class Resource:
    kind: str
    """``container`` or ``network``."""
    id: str
    name: str
    run_id: str
    labels: dict[str, str]
    created: datetime | None
    state: str
    """A container's status (running, exited, created, ...); empty for a network."""


@dataclass(frozen=True)
class Verdict:
    run_id: str
    remove: bool
    reason: str
    resources: tuple[Resource, ...]


def _created(text: object) -> datetime | None:
    match = _CREATED.match(text) if isinstance(text, str) else None
    if match is None:
        return None
    zone = "+00:00" if match[2] == "Z" else match[2]
    return datetime.fromisoformat(match[1] + zone)


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _inspect(docker: Docker, argv: Sequence[str]) -> list[dict[str, Any]]:
    """``docker inspect`` of several ids; one that vanished meanwhile is left out, not an error."""
    result = docker(argv, timeout=LIST_SECONDS)
    try:
        found = json.loads(result.stdout or b"[]")
    except json.JSONDecodeError:
        found = None
    if not isinstance(found, list):
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RunnerError(f"{' '.join(argv[:3])} failed ({result.code}): {message}")
    return cast(list[dict[str, Any]], found)


def find(docker: Docker) -> list[Resource]:
    """Every container and network labelled with a canitrace run id."""
    label = f"--filter=label={LABEL}"
    resources: list[Resource] = []
    ids = ok(docker, ["docker", "ps", "--all", "--quiet", "--no-trunc", label], LIST_SECONDS)
    container_ids = ids.stdout.decode().split()
    if container_ids:
        for info in _inspect(docker, ["docker", "inspect", "--type=container", *container_ids]):
            labels = cast(dict[str, str], _mapping(info.get("Config")).get("Labels") or {})
            resources.append(
                Resource(
                    "container",
                    str(info.get("Id", "")),
                    str(info.get("Name", "")).lstrip("/"),
                    labels.get(LABEL, ""),
                    labels,
                    _created(info.get("Created")),
                    str(_mapping(info.get("State")).get("Status", "")),
                )
            )
    ids = ok(docker, ["docker", "network", "ls", "--quiet", "--no-trunc", label], LIST_SECONDS)
    network_ids = ids.stdout.decode().split()
    if network_ids:
        for info in _inspect(docker, ["docker", "network", "inspect", *network_ids]):
            labels = cast(dict[str, str], info.get("Labels") or {})
            resources.append(
                Resource(
                    "network",
                    str(info.get("Id", "")),
                    str(info.get("Name", "")),
                    labels.get(LABEL, ""),
                    labels,
                    _created(info.get("Created")),
                    "",
                )
            )
    return [r for r in resources if _UUID.match(r.run_id) and r.id]


def _age(seconds: float) -> str:
    if seconds < 120:
        return f"{max(int(seconds), 0)}s"
    if seconds < 7200:
        return f"{int(seconds // 60)}min"
    return f"{seconds / 3600:.1f}h"


def judge(
    resources: Iterable[Resource],
    *,
    host: str,
    alive: Callable[[int, str | None], bool],
    now: datetime,
    stale_seconds: float = STALE_SECONDS,
) -> list[Verdict]:
    """Group the resources by run and decide, per run, whether it is gone."""
    runs: dict[str, list[Resource]] = {}
    for resource in resources:
        runs.setdefault(resource.run_id, []).append(resource)
    verdicts: list[Verdict] = []
    for run_id, members in sorted(runs.items()):
        owners = {
            (r.labels[OWNER_HOST], r.labels[OWNER_PID], r.labels.get(OWNER_STARTED))
            for r in members
            if OWNER_HOST in r.labels and OWNER_PID in r.labels
        }
        owner = next(iter(owners)) if len(owners) == 1 else None
        if owner is not None and owner[0] == host and owner[1].isdigit() and int(owner[1]) > 1:
            pid = int(owner[1])
            if alive(pid, owner[2]):
                verdicts.append(Verdict(run_id, False, f"owner process {pid} runs", (*members,)))
            else:
                verdicts.append(Verdict(run_id, True, f"owner process {pid} is gone", (*members,)))
            continue
        why = "no owner labels" if owner is None else f"owner on another host ({owner[0]})"
        newest = max((r.created or now for r in members), default=now)
        age = (now - newest).total_seconds()
        if age >= stale_seconds:
            reason = f"{why}, created {_age(age)} ago"
            verdicts.append(Verdict(run_id, True, reason, (*members,)))
        else:
            reason = f"{why}, created {_age(age)} ago; stale after {_age(stale_seconds)}"
            verdicts.append(Verdict(run_id, False, reason, (*members,)))
    return verdicts


def _remove(docker: Docker, argv: Sequence[str]) -> str | None:
    """Run a removal; something already gone counts as removed. Returns a problem or None."""
    try:
        result = docker(argv, timeout=REMOVE_SECONDS)
    except DockerTimeout as error:
        return f"{' '.join(argv[:3])} timed out: {error}"
    message = result.stderr.decode("utf-8", "replace").strip()
    if result.code == 0 or any(gone in message.lower() for gone in _GONE):
        return None
    return f"{' '.join(argv[:3])} failed ({result.code}): {message}"


def remove(docker: Docker, verdict: Verdict) -> list[str]:
    """Remove a run's containers, then its network. Idempotent. Returns problems."""
    problems: list[str] = []
    containers = [r.id for r in verdict.resources if r.kind == "container"]
    networks = [r.id for r in verdict.resources if r.kind == "network"]
    if containers:
        problem = _remove(docker, ["docker", "rm", "--force", "--volumes", *containers])
        problems += [problem] if problem else []
    for network in networks:  # one by one: a network still in use must not block the others
        problem = _remove(docker, ["docker", "network", "rm", network])
        problems += [problem] if problem else []
    return problems


@dataclass(frozen=True)
class Sweep:
    verdicts: list[Verdict]
    problems: list[str]


def sweep(
    docker: Docker,
    *,
    dry_run: bool = False,
    run_ids: Iterable[str] | None = None,
    host: str | None = None,
    alive: Callable[[int, str | None], bool] | None = None,
    now: Callable[[], datetime] | None = None,
    stale_seconds: float = STALE_SECONDS,
) -> Sweep:
    """Judge every canitrace run on the daemon (or only ``run_ids``) and remove the gone ones."""
    wanted = None if run_ids is None else set(run_ids)
    resources = [r for r in find(docker) if wanted is None or r.run_id in wanted]
    verdicts = judge(
        resources,
        host=socket.gethostname() if host is None else host,
        alive=owner_alive if alive is None else alive,
        now=datetime.now(UTC) if now is None else now(),
        stale_seconds=stale_seconds,
    )
    problems: list[str] = []
    if not dry_run:
        for verdict in verdicts:
            if verdict.remove:
                problems += [f"run {verdict.run_id}: {p}" for p in remove(docker, verdict)]
    return Sweep(verdicts, problems)


def describe(verdict: Verdict, *, dry_run: bool) -> str:
    """One line per run, for people."""
    action = ("would remove" if dry_run else "removed") if verdict.remove else "keeping"
    parts = [
        f"{r.name} ({r.state})" if r.kind == "container" else f"{r.name} (network)"
        for r in sorted(verdict.resources, key=lambda r: (r.kind, r.name))
    ]
    return f"{action} run {verdict.run_id}: {verdict.reason}: {', '.join(parts)}"
