"""Measure one subject, layer and scenario end to end (ADR-0013).

    python -m canitrace.measure --subject openai-python --layer L3 --scenario chat.basic \\
        --repeats 3 --out measurements

Builds the subject image, runs the repeats in the sandbox, scores them and writes result.json
and summary.json next to the evidence. Prints a JSON summary. Exits 0 when a result was written
(flaky checks included: they are part of the result), 1 when no trustworthy result could be
produced, 130 when interrupted.
"""

import argparse
import json
import signal
import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from types import FrameType

import canitrace
from canitrace.catalogue import CATALOGUE_DIR, CatalogueError, load_subject
from canitrace.documents import DocumentError
from canitrace.measure import DEFAULT_REPEATS, DEFAULT_TIMEOUT, MeasureError, measure
from canitrace.rubric import load_rubric
from canitrace.runner.execute import RunnerError, harness_info, run
from canitrace.runner.plan import PlanError
from canitrace.scoring import ScoringError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.measure",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    add("--subject", required=True, help="a subject id from the catalogue")
    add("--layer", required=True, choices=["L0", "L1", "L2", "L3", "L3-auto", "OBI"])
    add("--scenario", required=True, help="a scenario id; its latest version is run")
    add("--repeats", type=int, default=DEFAULT_REPEATS)
    add("--rubric", default="1", help="rubric version")
    add("--timeout", type=int, default=DEFAULT_TIMEOUT, help="wall-clock seconds per run")
    add("--catalogue", type=Path, default=CATALOGUE_DIR, help="the subjects directory")
    add("--out", type=Path, default=Path("measurements"))
    return parser


def _interrupt(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # As in the runner: SIGTERM takes the Ctrl-C path, so the sandbox is always removed.
    previous = {sig: signal.signal(sig, _interrupt) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return _measure(args)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _measure(args: argparse.Namespace) -> int:
    try:
        subject = load_subject(args.subject, args.catalogue)
        rubric = load_rubric(args.rubric)
        harness = harness_info()
        measurement = measure(
            subject,
            args.layer,
            args.scenario,
            out=args.out,
            rubric=rubric,
            scorer_version=canitrace.__version__,
            scorer_commit=harness.commit,
            run=partial(run, harness=harness),
            repeats=args.repeats,
            timeout_seconds=args.timeout,
        )
    except (
        CatalogueError,
        DocumentError,
        MeasureError,
        PlanError,
        RunnerError,
        ScoringError,
        OSError,
    ) as error:
        print(f"canitrace: measuring failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("canitrace: measuring interrupted; sandbox removed", file=sys.stderr)
        return 130
    summary = {
        "directory": str(measurement.directory),
        "flaky_checks": measurement.summary["flaky_checks"],
        "outcomes": measurement.summary["outcomes"],
    }
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
