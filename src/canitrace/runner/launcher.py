"""The shared launcher: how a layer's declared start command runs the driver (ADR-0029).

Each layer of a subject declares ``start``, the command a user starts their application with,
``{entrypoint}`` standing for the application's own file (``python {entrypoint}``,
``opentelemetry-instrument python {entrypoint}``, ``node --import ./telemetry.mjs
{entrypoint}``), and, when it has one, ``bootstrap``, the telemetry set-up file a user adds
(ADR-0029). The runner starts the subject container with exactly that command, where
``{entrypoint}`` is the driver and the runtime's fixed harness flags follow the interpreter.
Nothing else decides how a subject starts: images have no entrypoint of their own.

A bootstrap file is loaded the way its runtime loads one:

- Node.js preloads it: ``start`` names it, ``--import ./<file>``, and the image puts it in the
  working directory.
- Python has no preload flag, so the application imports it first (``import telemetry``). The
  driver is the application: the runner names the module in ``CANITRACE_BOOTSTRAP`` and the
  shared driver module imports it before anything else runs (``subjects/_shared/python``).

Pure: nothing here touches Docker or the file system.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

ENTRYPOINT = "{entrypoint}"
BOOTSTRAP_ENV = "CANITRACE_BOOTSTRAP"
"""The Python bootstrap module the driver imports first, set by the runner."""
SUBJECT_DIR = "/opt/subject"
"""Where an image keeps the driver and the bootstrap file; also its working directory."""
_TOKEN = re.compile(r"^[A-Za-z0-9@-][A-Za-z0-9@/._=:+-]*$|^\./[A-Za-z0-9_-][A-Za-z0-9._-]*$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Launcher:
    """How one runtime starts a driver."""

    interpreter: str
    """The command that runs the entry point, which ``start`` must contain once."""
    entrypoint: str
    """The driver, in the image, which ``{entrypoint}`` becomes."""
    flags: tuple[str, ...]
    """Harness flags after the interpreter when ``start`` begins with it."""
    wrapped_flags: tuple[str, ...]
    """Harness flags after the interpreter when a launcher (``opentelemetry-instrument``)
    runs it."""
    bootstrap_suffix: str
    preloads_bootstrap: bool
    """True: ``start`` loads the bootstrap file (``--import ./<file>``). False: the entry point
    imports it first, as a module named after the file."""


LAUNCHERS = {
    # -I isolates the driver from the environment and the script's directory. Under
    # opentelemetry-instrument, which works through a sitecustomize module on PYTHONPATH that -I
    # would ignore, -P keeps only the script's directory off sys.path. -B writes no bytecode.
    "python": Launcher(
        interpreter="python",
        entrypoint=f"{SUBJECT_DIR}/driver.py",
        flags=("-I", "-B"),
        wrapped_flags=("-P", "-B"),
        bootstrap_suffix=".py",
        preloads_bootstrap=False,
    ),
    "node": Launcher(
        interpreter="node",
        entrypoint=f"{SUBJECT_DIR}/driver.mjs",
        flags=(),
        wrapped_flags=(),
        bootstrap_suffix=".mjs",
        preloads_bootstrap=True,
    ),
}


def _shape_problems(launcher: Launcher, start: str) -> list[str]:
    tokens = start.split(" ")
    problems: list[str] = []
    if tokens[-1:] != [ENTRYPOINT] or tokens.count(ENTRYPOINT) != 1:
        problems.append(f"start must end with {ENTRYPOINT}, once: {start!r}")
    if tokens.count(launcher.interpreter) != 1:
        problems.append(f"start must run {launcher.interpreter} once: {start!r}")
    bad = [t for t in tokens if t != ENTRYPOINT and not _TOKEN.match(t)]
    if bad:
        problems.append(f"start has words that are not plain arguments: {bad}")
    return problems


def start_problems(runtime: str, start: str, bootstrap: str | None) -> list[str]:
    """Why ``start`` (with ``bootstrap``, a file name, or None) cannot run on ``runtime``."""
    launcher = LAUNCHERS.get(runtime)
    if launcher is None:
        return [f"no launcher for runtime {runtime!r}"]
    problems = _shape_problems(launcher, start)
    local = sorted(t for t in start.split(" ") if t.startswith("./"))
    if bootstrap is not None and not bootstrap.endswith(launcher.bootstrap_suffix):
        problems.append(f"a {runtime} bootstrap file ends with {launcher.bootstrap_suffix}")
    if launcher.preloads_bootstrap:
        expected = [] if bootstrap is None else [f"./{bootstrap}"]
        if local != expected:
            problems.append(f"start must load the bootstrap file and nothing else: {expected}")
        elif bootstrap is not None and f"--import ./{bootstrap}" not in start:
            problems.append(f"start must preload the bootstrap with --import ./{bootstrap}")
    else:
        if local:
            problems.append(f"start names local files {local}; {runtime} imports its bootstrap")
        if bootstrap is not None and not _MODULE.match(bootstrap.removesuffix(".py")):
            problems.append(f"bootstrap {bootstrap} is not an importable module name")
    return problems


def command(runtime: str, start: str) -> tuple[str, ...]:
    """The subject container's command: ``start`` with the driver for ``{entrypoint}`` and the
    runtime's harness flags after the interpreter. Raises ValueError if it cannot run."""
    launcher = LAUNCHERS.get(runtime)
    if launcher is None:
        raise ValueError(f"no launcher for runtime {runtime!r}")
    problems = _shape_problems(launcher, start)
    if problems:
        raise ValueError("; ".join(problems))
    tokens = start.split(" ")
    at = tokens.index(launcher.interpreter)
    flags = launcher.flags if at == 0 else launcher.wrapped_flags
    argv = [*tokens[: at + 1], *flags, *tokens[at + 1 :]]
    return tuple(launcher.entrypoint if t == ENTRYPOINT else t for t in argv)


def bootstrap_env(runtime: str, bootstraps: Sequence[str]) -> list[tuple[str, str]]:
    """What the subject needs in its environment to load its bootstrap files (file names)."""
    launcher = LAUNCHERS[runtime]
    if launcher.preloads_bootstrap or not bootstraps:
        return []
    if len(bootstraps) != 1:
        raise ValueError(f"a layer has at most one bootstrap file: {list(bootstraps)}")
    return [(BOOTSTRAP_ENV, bootstraps[0].removesuffix(launcher.bootstrap_suffix))]
