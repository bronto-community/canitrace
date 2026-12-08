"""Run one subject image in the sandbox and write its evidence (ADR-0012).

    python -m canitrace.runner --image IMAGE --subject-id ID --language python \\
        --package pypi NAME VERSION --runtime python 3.14.10 --scenario chat.basic \\
        --scenario-version 1 --layer L0 --lock uv.lock --lock-format uv --out runs

Prints a JSON summary. Exits 0 when the run completed (whatever the subject's own exit code),
1 when the sandbox could not be run.
"""

import argparse
import json
import signal
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

from canitrace.documents import DocumentError
from canitrace.runner.execute import RunnerError, run
from canitrace.runner.plan import Package, PlanError, RunSpec


def _config(item: str) -> tuple[str, str]:
    name, sep, value = item.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {item!r}")
    return name, value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.runner",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    add("--image", required=True, help="local subject image (resolved to its digest)")
    add("--subject-id", required=True)
    add("--language", required=True)
    add("--package", required=True, nargs=3, metavar=("ECOSYSTEM", "NAME", "VERSION"))
    add("--runtime", required=True, nargs=2, metavar=("NAME", "VERSION"))
    add("--scenario", required=True)
    add("--scenario-version", required=True, type=int)
    add("--layer", required=True, choices=["L0", "L1", "L2", "L3", "L3-auto", "OBI"])
    add(
        "--layer-package",
        action="append",
        default=[],
        nargs=3,
        metavar=("ECOSYSTEM", "NAME", "VERSION"),
    )
    add("--config", action="append", default=[], type=_config, metavar="NAME=VALUE")
    add("--lock", required=True, type=Path, help="the subject's lock file")
    add("--lock-format", required=True)
    add("--repeat-index", type=int, default=0)
    add("--repeat-of", type=int, default=1)
    add("--timeout", type=int, default=300, help="wall-clock seconds for the subject")
    add("--run-id", default=None, help="default: a new UUID")
    add("--out", type=Path, default=Path("runs"))
    return parser


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # SIGTERM (a cancelled CI job, a supervisor) takes the same path as Ctrl-C: the runner
    # removes the run's containers and network before it exits. A SIGINT that was ignored when
    # the process started (a background job) is turned back on for the same reason.
    previous = {sig: signal.signal(sig, _interrupt) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return _run(args)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _run(args: argparse.Namespace) -> int:
    spec = RunSpec(
        run_id=args.run_id or str(uuid.uuid4()),
        image=args.image,
        subject_id=args.subject_id,
        subject_language=args.language,
        subject_package=Package(*args.package),
        runtime_name=args.runtime[0],
        runtime_version=args.runtime[1],
        scenario_id=args.scenario,
        scenario_version=args.scenario_version,
        layer_id=args.layer,
        layer_packages=tuple(Package(*p) for p in args.layer_package),
        layer_config=dict(args.config),
        lock_path=args.lock,
        lock_format=args.lock_format,
        repeat_index=args.repeat_index,
        repeat_of=args.repeat_of,
        timeout_seconds=args.timeout,
    )
    try:
        outcome = run(spec, args.out)
    except (RunnerError, PlanError, DocumentError, OSError) as error:
        print(f"canitrace: run {spec.run_id} failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"canitrace: run {spec.run_id} interrupted; sandbox removed", file=sys.stderr)
        return 130
    summary = {
        "run_dir": str(outcome.run_dir),
        "exit_code": outcome.execution.exit_code,
        "timed_out": outcome.execution.timed_out,
        "artifacts": len(outcome.index["artifacts"]),
    }
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
