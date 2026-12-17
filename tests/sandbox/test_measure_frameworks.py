"""The Python framework subjects measured for real: image, sandbox, repeats, scoring (ADR-0013).

langchain-python (L0, L1 LangSmith's OpenTelemetry export, L3 the OpenTelemetry project's
instrumentation), langgraph-python (the same layers; its L3 declines to load without the langchain
package) and pydantic-ai-python (L0, L1 its built-in instrumentation, L2 Logfire), every
scenario each runs, two repeats each. As for openai-python, outcomes are compared with a golden
table per subject (``tests/fixtures/golden/measure/<subject>.json``), never with evidence digests.

To update the goldens after a reviewed change, rerun with CANITRACE_UPDATE_GOLDEN=1.
"""

import hashlib
import json
import re

import pytest

from canitrace.catalogue import load_subject
from canitrace.documents import canonical_json, validate
from tests.known_flaky import flaky_unexpected, mask
from tests.sandbox.measure_helpers import (
    VOLATILE,
    Subjects,
    otlp_sizes,
    scenarios,
    span_scopes,
    spans_by_content,
)

pytestmark = pytest.mark.docker

REPEATS = 2
LAYERS = {
    "langchain-python": ("L0", "L1", "L3", "L3-auto"),
    "langgraph-python": ("L0", "L1", "L3", "L3-auto"),
    "pydantic-ai-python": ("L0", "L1", "L2", "L3-auto"),
}
CASES = [
    (s, layer, scenario)
    for s, layers in LAYERS.items()
    for layer in layers
    for scenario in scenarios(s)
]
SUBJECT_VOLATILE = {
    # LangSmith exports the run's output as content; it embeds LangChain's per-run message id
    # (lc_run--<uuid>). In the tool scenarios the prompt is the conversation so far, which
    # carries those ids too, and the id langchain-core gives every message the driver creates
    # (lc_<uuid>); the mock's tool-call ids are fixed. Masked, the values agree between repeats.
    # agent.loop runs create_agent, a LangGraph graph, so LangGraph's per-run task id appears
    # in the checkpoint namespace LangSmith records (model:<id>, tools:<id>).
    "langchain-python": re.compile(
        r"\.attributes\[(gen_ai\.(completion|prompt)"
        r"|langsmith\.metadata\.(langgraph_)?checkpoint_ns)\]\.stringValue$"
    ),
    # The same, and LangGraph's per-run task id in the error LangGraph raises ("During task
    # with name 'model' and id ...").
    "langgraph-python": re.compile(
        r"\.attributes\[(gen_ai\.(completion|prompt)"
        r"|langsmith\.metadata\.(langgraph_)?checkpoint_ns"
        r"|exception\.message|exception\.stacktrace)\]\.stringValue$"
    ),
    # Pydantic AI gives every run and conversation a new UUIDv7 id.
    "pydantic-ai-python": re.compile(
        r"\.attributes\[(gen_ai\.agent\.call\.id|gen_ai\.conversation\.id)\]\.stringValue$"
    ),
}
SCOPES: dict[tuple[str, str], set[str]] = {
    ("langchain-python", "L1"): {"langsmith"},
    ("langchain-python", "L3"): {"opentelemetry.instrumentation.genai.langchain"},
    ("langgraph-python", "L1"): {"langsmith"},
    # The instrumentation's release requires the langchain package, which LangGraph does not
    # install, so opentelemetry-instrument skips it and nothing is exported.
    ("langgraph-python", "L3"): set(),
    ("pydantic-ai-python", "L1"): {"pydantic-ai"},
    ("pydantic-ai-python", "L2"): {"pydantic-ai"},
    # The zero-code bundle (ADR-0019) has nothing for these frameworks, and its openai-v2 does
    # not load (langchain: it needs a module util-genai 1.x dropped; pydantic-ai: httpx, which
    # openai 3 replaced with httpx2), so only the httpx instrumentation's spans arrive.
    ("langchain-python", "L3-auto"): {"opentelemetry.instrumentation.httpx"},
    ("langgraph-python", "L3-auto"): {"opentelemetry.instrumentation.httpx"},
    ("pydantic-ai-python", "L3-auto"): {"opentelemetry.instrumentation.httpx"},
}
"""The instrumentation scopes each instrumented layer's spans come from, and no others."""


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    cases = {s: [(layer, scenario) for t, layer, scenario in CASES if t == s] for s in LAYERS}
    return Subjects(tmp_path_factory.mktemp("measurements"), cases, REPEATS)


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
    """Signals vary only in times and ids. Spans are compared as a set: LangSmith hands its runs
    to OpenTelemetry from a background thread, so in the multi-step scenarios the order in which
    the same spans are exported varies from run to run (agent.loop, LangGraph)."""
    measurement = measurements[subject][layer, scenario]
    summary = measurement.summary
    assert flaky_unexpected(subject, layer, scenario, summary["flaky_checks"]) == []
    # measure() already refused a mock journal that differs between repeats.
    volatile = re.compile(f"{VOLATILE.pattern}|{SUBJECT_VOLATILE[subject].pattern}")
    first, *others = [spans_by_content(o, volatile) for o in measurement.outcomes]
    assert all(other == first for other in others), "traces vary beyond times and ids"
    for signal, fields in summary["otlp_varying"].items():
        if signal == "traces":
            continue
        unexpected = [f for f in fields if not volatile.search(f)]
        assert not unexpected, f"{signal} varies beyond times and ids: {unexpected}"


@pytest.mark.parametrize("subject", LAYERS)
def test_l0_emits_nothing(measurements: Subjects, subject: str) -> None:
    """No framework emits OpenTelemetry signals until telemetry is turned on."""
    for scenario in scenarios(subject):
        for sizes in otlp_sizes(measurements[subject]["L0", scenario]):
            assert set(sizes.values()) == {0}


@pytest.mark.parametrize(("subject", "layer"), SCOPES)
def test_spans_come_from_the_layers_instrumentation(
    measurements: Subjects, subject: str, layer: str
) -> None:
    for scenario in scenarios(subject):
        for outcome in measurements[subject][layer, scenario].outcomes:
            assert span_scopes(outcome) == SCOPES[subject, layer], scenario


@pytest.mark.parametrize("subject", LAYERS)
def test_runs_record_the_image_and_lock(measurements: Subjects, subject: str) -> None:
    catalogue = load_subject(subject)
    for (layer, _), measurement in measurements[subject].items():
        lock = catalogue.layers[layer].lock.read_bytes()
        manifests = [o.manifest for o in measurement.outcomes]
        assert len({m["environment"]["image_digest"] for m in manifests}) == 1
        assert {m["lock"]["sha256"] for m in manifests} == {hashlib.sha256(lock).hexdigest()}
        assert all(o.execution.exit_code == 0 for o in measurement.outcomes)
