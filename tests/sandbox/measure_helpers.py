"""Shared by the docker tests that measure catalogue subjects for real (ADR-0013)."""

import json
import os
import re
from functools import partial
from pathlib import Path
from typing import Any

import canitrace
from canitrace.catalogue import load_subject
from canitrace.measure import Measurement, measure
from canitrace.rubric import load_rubric
from canitrace.runner.execute import Outcome, harness_info, run

GOLDEN_DIR = Path(__file__).parent.parent / "fixtures" / "golden" / "measure"
SCENARIOS = ("chat.basic", "chat.cached", "chat.error")
VOLATILE = re.compile(
    r"([tT]imeUnixNano|\.traceId|\.spanId|\.parentSpanId|\[service\.instance\.id\]\.stringValue"
    r"|\[process\.pid\]\.intValue"
    r"|dataPoints\[\]\.(sum|min|max|bucketCounts\[\])|dataPoints\[\]\.exemplars\[\]\..+)$"
)
"""Fields that may differ between repeats: times, ids, the SDK's random instance id, the
process id (Logfire records it, and it is stable under Docker Desktop but not on Linux), and the
values of duration histograms. Anything else that varies is nondeterminism to look into."""

type Measurements = dict[tuple[str, str], Measurement]


def format_golden(table: dict[str, dict[str, Any]]) -> str:
    """One line per check, so a changed outcome is a one-line diff."""
    layers: list[str] = []
    for layer, scenarios in sorted(table.items()):
        blocks: list[str] = []
        for scenario, checks in sorted(scenarios.items()):
            rows = ",\n".join(f'      "{c}": {json.dumps(o)}' for c, o in sorted(checks.items()))
            blocks.append(f'    "{scenario}": {{\n{rows}\n    }}')
        layers.append(f'  "{layer}": {{\n' + ",\n".join(blocks) + "\n  }")
    return "{\n" + ",\n".join(layers) + "\n}\n"


def measure_cases(
    subject_id: str, cases: list[tuple[str, str]], out: Path, repeats: int
) -> Measurements:
    subject = load_subject(subject_id)
    harness = harness_info()
    return {
        (layer, scenario): measure(
            subject,
            layer,
            scenario,
            out=out,
            rubric=load_rubric("1"),
            scorer_version=canitrace.__version__,
            scorer_commit=harness.commit,
            run=partial(run, harness=harness),
            repeats=repeats,
        )
        for layer, scenario in cases
    }


class Subjects:
    """The measurements of each subject, made when a test first asks for that subject, so a run
    that selects one subject (``--subject``, see tests/conftest.py) measures only that one."""

    def __init__(self, out: Path, cases: dict[str, list[tuple[str, str]]], repeats: int) -> None:
        self._out = out
        self._cases = cases
        self._repeats = repeats
        self._measured: dict[str, Measurements] = {}
        self._goldens: dict[str, dict[str, Any]] = {}

    def __getitem__(self, subject: str) -> Measurements:
        if subject not in self._measured:
            self._measured[subject] = measure_cases(
                subject, self._cases[subject], self._out, self._repeats
            )
        return self._measured[subject]

    def golden(self, subject: str) -> dict[str, Any]:
        if subject not in self._goldens:
            self._goldens[subject] = golden_table(subject, self[subject])
        return self._goldens[subject]


def golden_table(subject_id: str, measurements: Measurements) -> dict[str, Any]:
    """The subject's golden. With CANITRACE_UPDATE_GOLDEN=1 the measured layers and scenarios are
    rewritten from the measurements and the rest is kept, so test modules that measure different
    layers of one subject (OBI has its own) share its golden."""
    golden = GOLDEN_DIR / f"{subject_id}.json"
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        table: dict[str, dict[str, Any]] = (
            json.loads(golden.read_text("utf-8")) if golden.exists() else {}
        )
        for (layer, scenario), measurement in measurements.items():
            table.setdefault(layer, {})[scenario] = measurement.summary["outcomes"]
        golden.write_text(format_golden(table), "utf-8")
    text = golden.read_text("utf-8")
    assert text == format_golden(json.loads(text)), "the golden is not in its canonical layout"
    return json.loads(text)


def span_scopes(outcome: Outcome) -> set[str]:
    """The instrumentation scopes of every span a run exported."""
    found: set[str] = set()
    traces = (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8")
    for line in traces.splitlines():
        for resource in json.loads(line)["resourceSpans"]:
            found |= {s["scope"]["name"] for s in resource["scopeSpans"]}
    return found


def otlp_sizes(measurement: Measurement) -> list[dict[str, int]]:
    """Per repeat, the size of each OTLP export by kind."""
    return [
        {a["kind"]: a["size_bytes"] for a in o.index["artifacts"] if a["kind"].startswith("otlp-")}
        for o in measurement.outcomes
    ]
