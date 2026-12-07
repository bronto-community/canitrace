"""Add measurements to the committed results tree (ADR-0014).

    python -m canitrace.results add measurements/openai-python/L3/chat.basic.v1 --to results

Copies each measurement's result.json and the manifest and evidence index of every repeat, byte
for byte, then loads the new entry with every check the site build makes. Raw evidence is not
copied. Exits 0 when every measurement was added, 1 otherwise.

    python -m canitrace.results check --results results

Loads every committed entry and exits 1 if any is invalid.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from canitrace.results import ResultsError, add_measurement, load_results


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
    check = commands.add_parser("check", help="validate the results tree")
    check.add_argument("--results", type=Path, default=Path("results"))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "add":
            for measurement in args.measurements:
                entry = add_measurement(measurement, args.to, replace=args.replace)
                print(entry.directory)
        else:
            print(f"{len(load_results(args.results))} results")
    except (ResultsError, OSError) as error:
        print(f"canitrace: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
