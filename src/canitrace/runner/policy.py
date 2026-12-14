"""The sandbox hardening policy, in one place (ADR-0006, ADR-0012).

``hardening`` gives the flags every container gets. ``violations`` inspects a finished
``docker create`` argv and lists every way it breaks the policy; the planner refuses a plan with
any violation, and a test runs it over every plan, so a later edit cannot quietly weaken the
sandbox. Options must be long options, one argument each (``--name`` or ``--name=value``), so the
argv can be checked without knowing docker's own parser.

The ``obi`` sidecar of layer OBI (ADR-0021) is the one exception: it runs as root with the
capabilities eBPF instrumentation needs, in the subject's PID namespace. ``privileges`` lists
exactly what it gets on top of the hardening, and ``violations`` refuses anything more, and
refuses all of it for every other role.

The eval (ADR-0030) adds three roles for its phase A, a second profile checked by the same
``violations``: ``agent``, the coding agent's container, ``proxy``, its egress proxy, and
``scan``, a one-shot container that checks an attempt's files for the agent key. They keep every
hardening flag. What they get on top is listed in ``EVAL_MOUNTS`` and refused for every other
role: the agent a writable workspace and a home directory it may execute from, the proxy and the
scan read-only harness code and the key file. Only the proxy is connected to a second network,
the egress network (``egress_network_violations``); the agent reaches nothing but the run's
internal network, where the proxy, the mock and the collector are. The measurement profile
(``mock``, ``collector``, ``subject``, ``obi``) does not change.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from canitrace.runner import obi

ROLES = ("mock", "collector", "subject", "obi", "agent", "proxy", "scan")
EVAL_ROLES = ("agent", "proxy", "scan")
USER = "65532:65532"
"""Non-root user and group for every container but ``obi``. Not in any image's passwd file."""

WRITABLE_PREFIX = "/evidence/"
"""The only place a container may have a writable mount. The subject gets no mounts at all."""


@dataclass(frozen=True)
class Limits:
    memory: str
    cpus: str
    pids: int
    tmp_size: str


LIMITS: Mapping[str, Limits] = MappingProxyType(
    {
        "mock": Limits(memory="256m", cpus="1", pids=64, tmp_size="16m"),
        "collector": Limits(memory="512m", cpus="1", pids=128, tmp_size="16m"),
        "subject": Limits(memory="1g", cpus="2", pids=256, tmp_size="64m"),
        "obi": Limits(memory="1g", cpus="2", pids=256, tmp_size="64m"),
        "agent": Limits(memory="6g", cpus="4", pids=1024, tmp_size="512m"),
        "proxy": Limits(memory="512m", cpus="1", pids=256, tmp_size="16m"),
        "scan": Limits(memory="512m", cpus="1", pids=64, tmp_size="16m"),
    }
)

WORKSPACE = "/workspace"
"""The agent's copy of the test repository, the one writable bind mount outside /evidence/."""
AGENT_HOME = "/home/agent"
AGENT_HOME_TMPFS = f"--tmpfs={AGENT_HOME}:rw,exec,nosuid,nodev,size=4g,mode=1777"
"""The agent's home: its tool's state and the toolchain's caches (uv, npm, Gradle, whose native
libraries must be executable). Gone with the container."""
READONLY_PREFIXES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "agent": ("/etc/canitrace/",),
        "proxy": ("/opt/canitrace/", "/run/canitrace/"),
        "scan": ("/opt/canitrace/", "/run/canitrace/", "/scan/"),
    }
)
"""Where each eval role may have read-only bind mounts: the site's CA certificate for the
agent; harness code, the key file (``/run/canitrace/``) and, for the scan, the files to scan."""
KEY_ENV = "ANTHROPIC_API_KEY"
"""The one variable the proxy and the scan may take from the caller's environment without a
value on the command line (``--env=NAME``), so the key never appears in an argv."""

LOG_MAX_SIZE = "32m"
"""Console output kept per container. Bounds what a noisy subject can write to the host disk."""

ALLOWED_OPTIONS = frozenset(
    {
        "cap-drop",
        "cpus",
        "env",
        "hostname",
        "init",
        "label",
        "log-driver",
        "log-opt",
        "memory",
        "memory-swap",
        "mount",
        "name",
        "network",
        "network-alias",
        "pids-limit",
        "pull",
        "read-only",
        "security-opt",
        "tmpfs",
        "user",
    }
)
"""Every option a container may be created with. Anything else (``--privileged``, ``--cap-add``,
``--device``, ``--volume``, ``--pid``, ``--ipc``, ``--userns``, ``--publish``, ``--runtime``,
``--sysctl`` and so on) is a violation until this policy is changed on purpose; ``--cap-add`` and
``--pid`` only for ``obi``, exactly as ``privileges`` gives them."""

SUBJECT_OPTIONS = frozenset({"entrypoint"})
"""Allowed for the subject only: under layer OBI the runner starts the image's own command
behind a gate (ADR-0021). It changes the command, not what the container may do."""

PRIVILEGED_OPTIONS = frozenset({"cap-add", "pid"})
"""Allowed for ``obi`` only, and only with exactly the values ``privileges`` gives."""

_REPEATABLE = frozenset({"cap-add", "env", "label", "log-opt", "mount", "network-alias"})


def subject_name(network: str) -> str:
    """The subject container's name in a run's network (``runner.plan`` names it so)."""
    return f"{network}-subject"


def privileges(role: str, network: str) -> list[str]:
    """What a container of ``role`` gets beyond the hardening: nothing, except for ``obi``,
    the capabilities eBPF instrumentation needs and the subject's PID namespace."""
    if role == "agent":
        return [AGENT_HOME_TMPFS]
    if role != "obi":
        return []
    return [
        *(f"--cap-add={cap}" for cap in obi.CAPABILITIES),
        f"--pid=container:{subject_name(network)}",
    ]


def hardening(role: str, network: str) -> list[str]:
    """The flags every container of ``role`` gets, in the order they appear in its argv.

    ``obi`` runs as root (``privileges``) and without ``--init``: in the subject's PID namespace
    docker-init would not be its init, and the subject's already is.
    """
    limits = LIMITS[role]
    return [
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--user={obi.USER if role == 'obi' else USER}",
        f"--pids-limit={limits.pids}",
        f"--memory={limits.memory}",
        f"--memory-swap={limits.memory}",
        f"--cpus={limits.cpus}",
        f"--tmpfs=/tmp:rw,noexec,nosuid,nodev,size={limits.tmp_size}",
        *([] if role == "obi" else ["--init"]),
        f"--network={network}",
        "--pull=never",
        "--log-driver=json-file",
        f"--log-opt=max-size={LOG_MAX_SIZE}",
        "--log-opt=max-file=1",
    ]


def _options(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split ``docker create`` arguments into options and the image with its command."""
    rest = list(argv[2:])
    for index, arg in enumerate(rest):
        if not arg.startswith("-"):
            return rest[:index], rest[index:]
    return rest, []


def _eval_mount_problems(fields: Mapping[str, str], value: str, role: str) -> list[str]:
    dst = fields.get("dst", "")
    if "readonly" in fields:
        if dst.startswith(READONLY_PREFIXES[role]):
            return []
        return [f"{role} gets read-only mounts only under {READONLY_PREFIXES[role]}: {value}"]
    if dst.startswith(WRITABLE_PREFIX) and role != "scan":
        return []
    if role == "agent" and dst == WORKSPACE:
        return []
    return [f"writable mounts for {role} only under {WRITABLE_PREFIX}: --mount={value}"]


def _mount_problems(value: str, role: str) -> list[str]:
    if role == "subject":
        return [f"the subject gets no mounts: --mount={value}"]
    if role == "obi" and "readonly" not in value.split(","):
        return [f"obi gets read-only mounts only: --mount={value}"]
    fields: dict[str, str] = {}
    for item in value.split(","):
        key, _, field_value = item.partition("=")
        fields[key] = field_value
    problems: list[str] = []
    if fields.get("type") != "bind":
        problems.append(f"mounts must be bind mounts: --mount={value}")
    if role in EVAL_ROLES:
        problems.extend(_eval_mount_problems(fields, f"--mount={value}", role))
    elif "readonly" not in fields and not fields.get("dst", "").startswith(WRITABLE_PREFIX):
        problems.append(f"writable mounts only under {WRITABLE_PREFIX}: --mount={value}")
    if set(fields) - {"type", "src", "dst", "readonly"}:
        problems.append(f"unexpected mount options: --mount={value}")
    return problems


def _user_problems(value: str, role: str) -> list[str]:
    if role == "obi":
        return [] if value == obi.USER else [f"obi runs as {obi.USER}: --user={value}"]
    user = value.split(":", 1)[0]
    if user in ("", "0", "root"):
        return [f"containers must not run as root: --user={value}"]
    return []


def violations(argv: Sequence[str], role: str, network: str) -> list[str]:
    """Every way a ``docker create`` argv breaks the policy for ``role``; empty if none."""
    if role not in ROLES:
        return [f"unknown role {role!r}"]
    if tuple(argv[:2]) != ("docker", "create"):
        return ["not a docker create command"]
    options, image_and_command = _options(argv)
    problems: list[str] = []
    if not image_and_command:
        problems.append("no image")
    if any("docker.sock" in arg for arg in argv):
        problems.append("the Docker socket must never reach a container")
    granted = privileges(role, network)
    allowed = ALLOWED_OPTIONS | (SUBJECT_OPTIONS if role == "subject" else frozenset[str]())
    names: list[str] = []
    for option in options:
        if not option.startswith("--"):
            problems.append(f"short options are not allowed: {option}")
            continue
        name, has_value, value = option[2:].partition("=")
        names.append(name)
        if name in PRIVILEGED_OPTIONS:
            if option not in granted:
                problems.append(f"option {option} is not allowed for {role}")
        elif name not in allowed:
            problems.append(f"option --{name} is not allowed")
        elif name == "security-opt" and value != "no-new-privileges":
            problems.append(f"only no-new-privileges may be set: {option}")
        elif name == "mount":
            problems.extend(_mount_problems(value, role))
        elif name == "user":
            problems.extend(_user_problems(value, role))
        elif name == "env" and (not has_value or "=" not in value):
            if not (role in ("proxy", "scan") and value == KEY_ENV):
                problems.append(f"environment variables need an explicit value: {option}")
        elif name == "tmpfs" and option not in (*hardening(role, network), *granted):
            problems.append(f"option {option} is not allowed for {role}")
    repeatable = _REPEATABLE | ({"tmpfs"} if role == "agent" else frozenset[str]())
    for name in sorted(set(names) - repeatable):
        if names.count(name) > 1:
            problems.append(f"--{name} given more than once")
    for option in sorted(set(options)):
        if option.startswith("--cap-add=") and options.count(option) > 1:
            problems.append(f"{option} given more than once")
    problems.extend(
        f"missing {required}"
        for required in (*hardening(role, network), *granted)
        if required not in options
    )
    return problems


def network_violations(argv: Sequence[str], run_label: str) -> list[str]:
    """Every way a ``docker network create`` argv breaks the policy; empty if none."""
    if tuple(argv[:3]) != ("docker", "network", "create"):
        return ["not a docker network create command"]
    problems: list[str] = []
    for required in ("--internal", "--driver=bridge", f"--label={run_label}"):
        if required not in argv:
            problems.append(f"missing {required}")
    allowed = {"--internal", "--driver=bridge"}
    for option in argv[3:-1]:
        if option not in allowed and not option.startswith("--label="):
            problems.append(f"network option {option} is not allowed")
    return problems


def egress_network_violations(argv: Sequence[str], run_label: str) -> list[str]:
    """Every way the eval's egress network breaks the policy: it is the one network that is not
    internal, so it carries the run's label and an ``eval-egress`` role label, and nothing but
    the proxy is ever connected to it (``connect_violations``)."""
    if tuple(argv[:3]) != ("docker", "network", "create"):
        return ["not a docker network create command"]
    problems: list[str] = []
    for required in (
        "--driver=bridge",
        f"--label={run_label}",
        "--label=canitrace.role=eval-egress",
    ):
        if required not in argv:
            problems.append(f"missing {required}")
    for option in argv[3:-1]:
        if option != "--driver=bridge" and not option.startswith("--label="):
            problems.append(f"network option {option} is not allowed")
    return problems


def connect_violations(argv: Sequence[str], egress: str, proxy: str) -> list[str]:
    """``docker network connect`` is allowed for one thing: the proxy joining the egress
    network, without aliases or addresses."""
    if list(argv) != ["docker", "network", "connect", egress, proxy]:
        return [f"only the proxy may join the egress network: {' '.join(argv)}"]
    return []
