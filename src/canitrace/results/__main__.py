"""Add measurements to the committed results tree (ADR-0014) and store their evidence (ADR-0024).

    python -m canitrace.results add measurements/openai-python/L3/chat.basic.v1 --to results

Verifies every repeat's run directory against its evidence index and scans it for secrets and
details of this machine, then copies each measurement's result.json and the manifest and
evidence index of every repeat, byte for byte, and loads the new entry with every check the site
build makes. Raw evidence is not copied into the tree: each run is packed into the local evidence
store (--evidence-store, ``evidence-store/``) as ``<digest>.tar.gz``, for
``python -m canitrace.evidence upload``. Exits 0 when every measurement was added, 1 otherwise.

    python -m canitrace.results check --results results [--evidence github|DIR]

Loads every committed entry and exits 1 if any is invalid. With --evidence, also requires the
evidence bundle of every repeat to be stored there (``github``: the repository's releases, or
GH_REPO), downloads each and re-hashes it against the committed evidence digest; with
--evidence-listed-only it only checks that every bundle is listed.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from canitrace.evidence import (
    DEFAULT_STORE,
    EvidenceError,
    LocalStore,
    check_stored,
    committed,
    open_store,
    private,
    read_run,
)
from canitrace.results import ResultsError, add_measurement, load_results, runs


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.results",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="copy measurements into the results tree")
    add.add_argument("measurements", nargs="+", type=Path, help="measurement directories")
    add.add_argument("--to", type=Path, default=Path("results"), help="the results tree")
    add.add_argument("--replace", action="store_true", help="replace an existing entry")
    add.add_argument("--evidence-store", type=Path, default=DEFAULT_STORE)
    add.add_argument(
        "--without-evidence",
        action="store_true",
        help="do not pack the runs (CI then fails until their evidence is uploaded)",
    )
    check = commands.add_parser("check", help="validate the results tree")
    check.add_argument("--results", type=Path, default=Path("results"))
    check.add_argument("--evidence", help="also verify stored evidence: github[:OWNER/NAME] or DIR")
    check.add_argument(
        "--evidence-listed-only",
        action="store_true",
        help="with --evidence, check that each bundle is stored without downloading it",
    )
    return parser


def _add(args: argparse.Namespace) -> None:
    store = LocalStore(args.evidence_store)
    for measurement in args.measurements:
        # Evidence first: a run that does not verify or is not private is never added.
        bundles = [] if args.without_evidence else [private(read_run(r)) for r in runs(measurement)]
        entry = add_measurement(measurement, args.to, replace=args.replace)
        for bundle in bundles:
            store.put(bundle)
        print(entry.directory)


def _check(args: argparse.Namespace) -> int:
    entries = load_results(args.results)
    print(f"{len(entries)} results")
    if args.evidence is None:
        return 0
    wanted = committed(entries)
    problems = check_stored(
        wanted, open_store(args.evidence), download=not args.evidence_listed_only
    )
    for problem in problems:
        print(f"canitrace: {problem}", file=sys.stderr)
    if problems:
        print(f"{len(problems)} problems with the {len(wanted)} evidence bundles")
        return 1
    how = "listed" if args.evidence_listed_only else "verified"
    print(f"all {len(wanted)} evidence bundles {how}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "add":
            _add(args)
        else:
            return _check(args)
    except (ResultsError, EvidenceError, OSError) as error:
        print(f"canitrace: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
