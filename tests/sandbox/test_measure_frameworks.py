"""The Python framework subjects measured for real: image, sandbox, repeats, scoring (ADR-0013).

langchain-python (L0, L1 LangSmith's OpenTelemetry export, L3 the OpenTelemetry project's
instrumentation) and pydantic-ai-python (L0, L1 its built-in instrumentation, L2 Logfire), every
scenario, two repeats each. As for openai-python, outcomes are compared with a golden table per
subject (``tests/fixtures/golden/measure/<subject>.json``), never with evidence digests.

To update the goldens after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from tests.known_flaky import flaky_unexpected, mask
from tests.sandbox.measure_helpers import (
    SCENARIOS,
    VOLATILE,
    Measurements,
    golden_table,
    measure_cases,
    otlp_sizes,
)

pytestmark = pytest.mark.docker

REPEATS = 2
LAYERS = {"langchain-python": ("L0", "L1", "L3"), "pydantic-ai-python": ("L0", "L1", "L2")}
CASES = [
    (s, layer, scenario)
    for s, layers in LAYERS.items()
    for layer in layers
    for scenario in SCENARIOS
]
SUBJECT_VOLATILE = {
    # LangSmith exports the run's output as content; it embeds LangChain's per-run message id
    # (lc_run--<uuid>).
    "langchain-python": re.compile(r"\.attributes\[gen_ai\.completion\]\.stringValue$"),
    # Pydantic AI gives every run and conversation a new UUIDv7 id.
    "pydantic-ai-python": re.compile(
        r"\.attributes\[(gen_ai\.agent\.call\.id|gen_ai\.conversation\.id)\]\.stringValue$"
    ),
}
SCOPES = {
    ("langchain-python", "L1"): {"langsmith"},
    ("langchain-python", "L3"): {"opentelemetry.instrumentation.genai.langchain"},
    ("pydantic-ai-python", "L1"): {"pydantic-ai"},
    ("pydantic-ai-python", "L2"): {"pydantic-ai"},
}
"""The instrumentation scopes each instrumented layer's spans come from, and no others."""


class Subjects:
    """Each subject is measured when a test first asks for it, so ``-k <subject>`` measures only
    that subject (CI can split the sandbox job by subject)."""

    def __init__(self, out: Path) -> None:
        self._out = out
        self._measured: dict[str, Measurements] = {}
        self._goldens: dict[str, dict[str, Any]] = {}

    def __getitem__(self, subject: str) -> Measurements:
        if subject not in self._measured:
            cases = [(layer, scenario) for s, layer, scenario in CASES if s == subject]
            self._measured[subject] = measure_cases(subject, cases, self._out, REPEATS)
        return self._measured[subject]

    def golden(self, subject: str) -> dict[str, Any]:
        if subject not in self._goldens:
            self._goldens[subject] = golden_table(subject, self[subject])
        return self._goldens[subject]


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    return Subjects(tmp_path_factory.mktemp("measurements"))


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_result_is_valid_and_canonical(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    measurement = measurements[subject][layer, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)
    assert len(measurement.result["inputs"]["evidence"]) == REPEATS


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_outcomes_match_the_golden(
    measurements: Subjects, subject: str, layer: str, scenario: str
) -> None:
    outcomes = measurements[subject][layer, scenario].summary["outcomes"]
    expected = measurements.golden(subject)[layer][scenario]
    assert mask(subject, layer, scenario, outcomes) == mask(subject, layer, scenario, expected)


@pytest.mark.parametrize(("subject", "layer", "scenario"), CASES)
def test_repeats_agree(measurements: Subjects, subject: str, layer: str, scenario: str) -> None:
    summary = measurements[subject][layer, scenario].summary
    assert flaky_unexpected(subject, layer, scenario, summary["flaky_checks"]) == []
    # measure() already refused a mock journal that differs between repeats.
    for signal, fields in summary["otlp_varying"].items():
        unexpected = [
            f for f in fields if not (VOLATILE.search(f) or SUBJECT_VOLATILE[subject].search(f))
        ]
        assert not unexpected, f"{signal} varies beyond times and ids: {unexpected}"


@pytest.mark.parametrize("subject", LAYERS)
def test_l0_emits_nothing(measurements: Subjects, subject: str) -> None:
    """Neither framework emits OpenTelemetry signals until telemetry is turned on."""
    for scenario in SCENARIOS:
        for sizes in otlp_sizes(measurements[subject]["L0", scenario]):
            assert set(sizes.values()) == {0}


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in SCENARIOS:
        for outcome in measurements[subject][layer, scenario].outcomes:
            found: set[str] = set()
            traces = (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8")
            for line in traces.splitlines():
                for resource in json.loads(line)["resourceSpans"]:
                    found |= {s["scope"]["name"] for s in resource["scopeSpans"]}
            assert found == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", LAYERS)
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
