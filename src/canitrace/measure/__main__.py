"""Measure subjects, layers and scenarios end to end (ADR-0013).

    python -m canitrace.measure --subject openai-python --layer L3 --scenario chat.basic \\
        --repeats 3 --out measurements
    python -m canitrace.measure --all --jobs 4 --out measurements

For each subject, layer and scenario: builds the subject image, runs the repeats in the sandbox,
scores them and writes result.json and summary.json next to the evidence. --subject, --layer and
--scenario may be repeated; a subject without --layer is measured on every layer it has, without
--scenario on every scenario it runs, and --all measures every subject of the catalogue. --jobs
measures that many cases at once (at most 4; layer OBI one at a time). Prints one JSON summary
per case, in the same order whatever --jobs is. Exits 0 when every result was written (flaky
checks included: they are part of the result), 1 when any case produced no trustworthy result,
130 when interrupted.
"""

import argparse
import json
import sys
import traceback
from collections.abc import Sequence
from functools import partial
from pathlib import Path

import canitrace
from canitrace.catalogue import CATALOGUE_DIR, CatalogueError, load_subject, subject_ids
from canitrace.documents import DocumentError
from canitrace.measure import (
    DEFAULT_REPEATS,
    DEFAULT_TIMEOUT,
    MeasureError,
    Measurement,
    ensure_subject_image,
    measure,
)
from canitrace.measure.parallel import LAYER_ORDER, MAX_JOBS, Case, Done, plan_cases, run_cases
from canitrace.rubric import load_rubric
from canitrace.runner.dockercli import Docker, StoppableDocker
from canitrace.runner.execute import (
    RunnerError,
    harness_info,
    run,
    signals_interrupt,
    subprocess_docker,
)
from canitrace.runner.plan import PlanError
from canitrace.scoring import ScoringError

EXPECTED = (
    CatalogueError,
    DocumentError,
    MeasureError,
    PlanError,
    RunnerError,
    ScoringError,
    OSError,
)
"""Errors that mean a case produced no trustworthy result; anything else is a bug."""


def _jobs(text: str) -> int:
    jobs = int(text)
    if jobs < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    if jobs > MAX_JOBS:
        print(f"canitrace: --jobs {jobs} is capped at {MAX_JOBS}", file=sys.stderr)
    return min(jobs, MAX_JOBS)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.measure",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--subject", action="append", help="a subject id from the catalogue (repeatable)"
    )
    which.add_argument("--all", action="store_true", help="every subject of the catalogue")
    add("--layer", action="append", choices=LAYER_ORDER, help="default: every layer (repeatable)")
    add("--scenario", action="append", help="default: every scenario it runs (repeatable)")
    add("--repeats", type=int, default=DEFAULT_REPEATS)
    add("--rubric", default="2", help="rubric version")
    add("--timeout", type=int, default=DEFAULT_TIMEOUT, help="wall-clock seconds per run")
    add("--jobs", type=_jobs, default=1, help=f"cases measured at once, 1 to {MAX_JOBS}")
    add("--catalogue", type=Path, default=CATALOGUE_DIR, help="the subjects directory")
    add("--out", type=Path, default=Path("measurements"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # As in the runner: SIGTERM and SIGHUP take the Ctrl-C path, so the sandbox is removed.
    with signals_interrupt():
        return _measure(args)


def _measure(args: argparse.Namespace) -> int:
    try:
        ids: list[str] = subject_ids(args.catalogue) if args.all else args.subject
        subjects = {i: load_subject(i, args.catalogue) for i in dict.fromkeys(ids)}
        cases, notes = plan_cases(subjects.values(), args.layer, args.scenario)
        rubric = load_rubric(args.rubric)
        harness = harness_info()
    except EXPECTED as error:
        print(f"canitrace: measuring failed: {error}", file=sys.stderr)
        return 1
    for note in notes:
        print(f"canitrace: not measured: {note}", file=sys.stderr)
    if not cases:
        print("canitrace: measuring failed: nothing to measure", file=sys.stderr)
        return 1

    # One job runs in this thread with the plain docker CLI, which Ctrl-C stops. Several run in
    # threads that a signal does not reach; their docker commands are stopped through ``docker``.
    docker: Docker = subprocess_docker if args.jobs == 1 else StoppableDocker()

    def work(case: Case) -> Measurement:
        return measure(
            subjects[case.subject],
            case.layer,
            case.scenario,
            out=args.out,
            rubric=rubric,
            scorer_version=canitrace.__version__,
            scorer_commit=harness.commit,
            run=partial(run, harness=harness, docker=docker),
            build=partial(ensure_subject_image, docker=docker),
            repeats=args.repeats,
            timeout_seconds=args.timeout,
        )

    def report(position: int, done: Done[Measurement]) -> None:
        where = "" if len(cases) == 1 else f"{done.case}: "
        measurement = done.value
        if measurement is None:
            if not isinstance(done.error, EXPECTED):
                traceback.print_exception(done.error, file=sys.stderr)
            print(f"canitrace: measuring failed: {where}{done.error}", file=sys.stderr)
            return
        summary = {
            "directory": str(measurement.directory),
            "flaky_checks": measurement.summary["flaky_checks"],
            "outcomes": measurement.summary["outcomes"],
        }
        print(json.dumps(summary, sort_keys=True), flush=True)
        if len(cases) > 1:
            print(f"canitrace: measured {position + 1}/{len(cases)}: {done.case}", file=sys.stderr)

    def stop() -> None:
        if isinstance(docker, StoppableDocker):
            docker.stop()

    try:
        outcomes = run_cases(cases, work, jobs=args.jobs, report=report, on_interrupt=stop)
    except KeyboardInterrupt:
        print("canitrace: measuring interrupted; sandbox removed", file=sys.stderr)
        return 130
    return 0 if all(done.error is None for done in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
