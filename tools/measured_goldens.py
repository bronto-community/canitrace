"""Update the subjects' golden outcome tables from measurements (ADR-0013).

    uv run python -m tools.measured_goldens measurements [--goldens DIR]

Reads the summary.json of every measurement under the directory, laid out as
``python -m canitrace.measure`` writes it (``<subject>/<layer>/<scenario>.v<N>/``), and does what
``CANITRACE_UPDATE_GOLDEN=1`` does in the docker tests: in each measured subject's golden
(``tests/fixtures/golden/measure/<subject>.json``) the measured layers and scenarios are
rewritten and the rest is kept. Prints the goldens it wrote. A golden is the outcome per check,
never a digest, so it does not depend on the repeat count unless a check is flaky.
"""

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from canitrace.measure import SUMMARY_FILE
from tests.sandbox.measure_helpers import GOLDEN_DIR, format_golden

_MEASUREMENT = re.compile(r"^(?P<scenario>.+)\.v[0-9]+$")

type Table = dict[str, dict[str, Any]]


def measured_outcomes(measurements: Path) -> dict[str, Table]:
    """Per subject, layer and scenario, the outcomes of each measurement under ``measurements``."""
    found: dict[str, Table] = {}
    for summary in sorted(measurements.glob(f"*/*/*/{SUMMARY_FILE}")):
        directory = summary.parent
        match = _MEASUREMENT.match(directory.name)
        if match is None:
            continue
        subject, layer = directory.parent.parent.name, directory.parent.name
        outcomes = json.loads(summary.read_bytes())["outcomes"]
        found.setdefault(subject, {}).setdefault(layer, {})[match["scenario"]] = outcomes
    return found


def update_goldens(measurements: Path, goldens: Path) -> list[Path]:
    """Rewrite the measured entries of each measured subject's golden. Returns the files."""
    written: list[Path] = []
    for subject, measured in sorted(measured_outcomes(measurements).items()):
        golden = goldens / f"{subject}.json"
        table: Table = json.loads(golden.read_text("utf-8")) if golden.exists() else {}
        for layer, scenarios in measured.items():
            table.setdefault(layer, {}).update(scenarios)
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(format_golden(table), "utf-8")
        written.append(golden)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.measured_goldens", description=__doc__)
    parser.add_argument("measurements", type=Path, help="the --out directory of a measurement")
    parser.add_argument("--goldens", type=Path, default=GOLDEN_DIR, help="the goldens directory")
    args = parser.parse_args(argv)
    written = update_goldens(args.measurements, args.goldens)
    if not written:
        print(f"no measurements under {args.measurements}", file=sys.stderr)
        return 1
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
