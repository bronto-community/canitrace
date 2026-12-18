"""Layer OBI measured for real: L0's image with OBI next to it (ADR-0021).

Every subject that offers OBI is measured on every scenario it runs, with two repeats. This needs
a Docker host that can run eBPF programs: GitHub's ubuntu-24.04 runners and Docker Desktop can. The
outcomes are compared with the subject's golden table like the other layers'.
"""

import json
import re

import pytest

from canitrace.catalogue import load_subject, obi_package, subject_ids
from canitrace.documents import canonical_json, validate
from canitrace.runner import evidence, obi
from canitrace.runner.plan import mock_host, pinned_images
from tests.known_flaky import flaky_unexpected, mask
from tests.sandbox.measure_helpers import VOLATILE, Subjects, scenarios, spans_by_content

pytestmark = pytest.mark.docker

REPEATS = 2
SUBJECTS = [s for s in subject_ids() if obi.LAYER in load_subject(s).layers]
CASES = [(subject, scenario) for subject in SUBJECTS for scenario in scenarios(subject)]
"""Parametrized with the subject, like every subject's tests, so ``--subject`` selects them."""

OBI_VOLATILE = re.compile(r"\[network\.peer\.address\]\.stringValue$")
"""OBI also records the mock's address on the run's own network, which Docker picks per run."""


@pytest.fixture(scope="module")
def measurements(tmp_path_factory: pytest.TempPathFactory) -> Subjects:
    cases = {s: [(obi.LAYER, scenario) for t, scenario in CASES if t == s] for s in SUBJECTS}
    return Subjects(tmp_path_factory.mktemp("measurements"), cases, REPEATS)


@pytest.mark.parametrize(("subject", "scenario"), CASES)
def test_result_is_valid_and_canonical(measurements: Subjects, subject: str, scenario: str) -> None:
    measurement = measurements[subject][obi.LAYER, scenario]
    written = (measurement.directory / "result.json").read_bytes()
    assert validate(json.loads(written)) == "result"
    assert written == canonical_json(measurement.result)


@pytest.mark.parametrize(("subject", "scenario"), CASES)
def test_outcomes_match_the_golden(measurements: Subjects, subject: str, scenario: str) -> None:
    outcomes = measurements[subject][obi.LAYER, scenario].summary["outcomes"]
    expected = measurements.golden(subject)[obi.LAYER][scenario]
    assert mask(subject, obi.LAYER, scenario, outcomes) == mask(
        subject, obi.LAYER, scenario, expected
    )


@pytest.mark.parametrize(("subject", "scenario"), CASES)
def test_repeats_agree(measurements: Subjects, subject: str, scenario: str) -> None:
    """Spans vary only in times, ids and addresses. OBI exports its metrics every second until it
    is stopped, so how many exports a run has depends on timing and they are not compared field
    by field; the golden pins what they carry. OBI also batches spans on a one-second timer, so
    how a run's spans split across export requests depends on timing (agent.loop's three calls can
    land in two requests), and some subjects' own pipelines export in a varying order: spans are
    therefore compared by content when their positions differ (ADR-0032)."""
    measurement = measurements[subject][obi.LAYER, scenario]
    summary = measurement.summary
    assert flaky_unexpected(subject, obi.LAYER, scenario, summary["flaky_checks"]) == []
    for signal in ("traces", "logs"):
        fields = summary["otlp_varying"][signal]
        unexpected = [f for f in fields if not (VOLATILE.search(f) or OBI_VOLATILE.search(f))]
        if signal == "traces" and unexpected:
            volatile = re.compile(f"{VOLATILE.pattern}|{OBI_VOLATILE.pattern}")
            first, *others = [spans_by_content(o, volatile) for o in measurement.outcomes]
            assert all(other == first for other in others), "the spans differ"
            continue
        assert not unexpected, f"{signal} varies beyond times, ids and addresses: {unexpected}"


@pytest.mark.parametrize("subject", SUBJECTS)
def test_runs_record_obi(measurements: Subjects, subject: str) -> None:
    """Each run names the pinned OBI image and its configuration, keeps OBI's log, and OBI
    instrumented the subject's process before the driver ran."""
    reference = pinned_images()[obi.IMAGE_KEY].reference
    for (_, scenario), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            layer = outcome.manifest["layer"]
            assert layer["packages"] == [obi_package().document()]
            assert layer["sidecar"]["image"] == reference
            assert outcome.execution.exit_code == 0, scenario
            log = (outcome.run_dir / evidence.SIDECAR_LOG_FILE).read_text("utf-8")
            assert 'msg="instrumenting process"' in log
            assert obi.READY_LOG in log
            assert "successfully exiting" in log


@pytest.mark.parametrize("subject", SUBJECTS)
def test_obi_sees_the_call(measurements: Subjects, subject: str) -> None:
    """Whatever it makes of it, OBI exports a client span for the call to the mock in every run:
    the gate held the driver until OBI was attached. The subject calls the mock by the name its
    API is wired with (``mock``, or an Azure-shaped host for Azure OpenAI, ADR-0025)."""
    host = mock_host(load_subject(subject).api)
    for (_, scenario), measurement in measurements[subject].items():
        for outcome in measurement.outcomes:
            found = False
            traces = (outcome.run_dir / "otlp-traces.jsonl").read_text("utf-8")
            for line in traces.splitlines():
                for resource in json.loads(line)["resourceSpans"]:
                    attributes = {a["key"]: a["value"] for a in resource["resource"]["attributes"]}
                    distro = attributes.get("telemetry.distro.name", {}).get("stringValue")
                    if distro != "opentelemetry-ebpf-instrumentation":
                        continue
                    for scope in resource["scopeSpans"]:
                        for span in scope["spans"]:
                            peer = {a["key"]: a["value"] for a in span["attributes"]}
                            to_mock = peer.get("server.address", {}).get("stringValue") == host
                            found |= to_mock and span["kind"] == 3  # SPAN_KIND_CLIENT
            assert found, f"{scenario}: no OBI client span to the mock"
