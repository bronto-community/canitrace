"""Shared by the docker tests that measure catalogue subjects for real (ADR-0013)."""

import json
import os
import re
from functools import partial
from pathlib import Path
from typing import Any, cast

import canitrace
from canitrace.catalogue import load_subject
from canitrace.evidence import pack, private, read_run, unpack
from canitrace.measure import Measurement, measure
from canitrace.rubric import DEFAULT_API, load_rubric, load_scenario
from canitrace.runner.execute import Outcome, harness_info, run

GOLDEN_DIR = Path(__file__).parent.parent / "fixtures" / "golden" / "measure"
RUBRIC = "2"
"""The rubric the committed results and the goldens are scored with (ADR-0033)."""


def scenarios(subject_id: str) -> tuple[str, ...]:
    """The scenarios a subject runs, as its catalogue entry lists them; skipped ones are not."""
    return load_subject(subject_id).scenarios


def requests(measurement: Measurement) -> int:
    """The requests each run of a measurement makes to the mock: one per turn of its scenario,
    as the API it speaks scripts them (a single-turn scenario lists no turns and makes one)."""
    scenario = measurement.result["scenario"]
    api = scenario.get("api", DEFAULT_API)
    truth = load_scenario(scenario["id"], scenario["version"], api)["truth"]
    return len(truth.get("turns", [])) or 1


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
    measured = {
        (layer, scenario): measure(
            subject,
            layer,
            scenario,
            out=out,
            rubric=load_rubric(RUBRIC),
            scorer_version=canitrace.__version__,
            scorer_commit=harness.commit,
            run=partial(run, harness=harness),
            repeats=repeats,
        )
        for layer, scenario in cases
    }
    for measurement in measured.values():
        check_evidence_is_storable(measurement)
    return measured


def check_evidence_is_storable(measurement: Measurement) -> None:
    """Every run packs into a bundle that verifies and holds nothing private (ADR-0024): no
    secret, and nothing about the machine that measured, the CI runner included."""
    for outcome in measurement.outcomes:
        bundle = private(read_run(outcome.run_dir))
        assert unpack(pack(bundle), bundle.digest).files == bundle.files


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


def _leaves(value: object, path: str, into: dict[str, object]) -> None:
    """Leaf values by path; OTLP key-value lists keyed by their key, other lists by index."""
    if isinstance(value, dict):
        for key, item in cast(dict[str, object], value).items():
            _leaves(item, f"{path}.{key}", into)
    elif isinstance(value, list):
        for position, item in enumerate(cast(list[object], value)):
            pair: dict[str, object] = (
                cast(dict[str, object], item) if isinstance(item, dict) else {}
            )
            if "key" in pair and "value" in pair:
                _leaves(pair["value"], f"{path}[{pair['key']}]", into)
            else:
                _leaves(cast(object, item), f"{path}[{position}]", into)
    else:
        into[path] = value


def spans_by_content(outcome: Outcome, volatile: re.Pattern[str]) -> list[str]:
    """Every span a run exported with its resource and scope, fields matching ``volatile``
    left out, sorted: what the run exported regardless of the order its exports arrived in."""
    found: list[str] = []
    traces = (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8")
    for line in traces.splitlines():
        for resource in json.loads(line)["resourceSpans"]:
            for scope in resource["scopeSpans"]:
                for span in scope["spans"]:
                    flat: dict[str, object] = {}
                    whole = {"resource": resource["resource"], "scope": scope["scope"]}
                    _leaves({**whole, "spans[]": span}, "", flat)
                    kept = {k: v for k, v in flat.items() if not volatile.search(k)}
                    found.append(json.dumps(kept, sort_keys=True))
    return sorted(found)


def otlp_sizes(measurement: Measurement) -> list[dict[str, int]]:
    """Per repeat, the size of each OTLP export by kind."""
    return [
        {a["kind"]: a["size_bytes"] for a in o.index["artifacts"] if a["kind"].startswith("otlp-")}
        for o in measurement.outcomes
    ]
