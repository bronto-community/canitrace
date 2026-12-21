"""The capability score and its ring (ADR-0027, section 2): one test per row of the edge-case
table, and the committed numbers ADR-0027 lists."""

import pytest

from canitrace.results import load_results
from canitrace.site.markup import ring
from canitrace.site.score import GAP, Score, in_process, percent, score
from canitrace.site.verdict import Standing
from tests.results_helpers import RESULTS


def _standing(layer: str, capability: int, of: int = 36) -> Standing:
    return Standing(layer, capability, of, capability, of)


def test_percent_rounds_half_up_but_never_to_the_ends() -> None:
    assert percent(36, 36) == 100
    assert percent(0, 36) == 0
    assert percent(35, 36) == 97
    assert percent(1, 36) == 3
    assert percent(32, 36) == 89
    assert percent(26, 36) == 72
    assert percent(30, 32) == 94
    assert percent(1, 8) == 13  # 12.5, half up
    assert percent(199, 200) == 99  # 99.5 would round to 100
    assert percent(1, 201) == 1  # 0.497 would round to 0
    for bad in ((1, 0), (-1, 3), (4, 3)):
        with pytest.raises(ValueError, match="not a score"):
            percent(*bad)


def test_the_usual_ring_out_of_the_box_then_the_gain() -> None:
    found = Score(best=_standing("OBI", 32), out_of_the_box=_standing("L0", 26))
    assert (found.best_percent, found.base_percent, found.gain) == (89, 72, 17)
    assert found.segments() == [("base", 0, 72 - GAP), ("gain", 72, 17)]
    assert found.title() == (
        "89 of 100: 32 of 36 checks with the best setup. Out of the box: 26 of 36 (72)."
    )
    assert found.lead() == (
        "Out of the box you get <b>72</b>. With eBPF instrumentation (OBI) you get to "
        '<span class="hl">89</span>.'
    )
    # Reaching 100 leaves the gap before the top as well.
    full = Score(best=_standing("L3", 36), out_of_the_box=_standing("L0", 26))
    assert full.segments() == [("base", 0, 72 - GAP), ("gain", 72, 28 - GAP)]


def test_no_telemetry_out_of_the_box_is_all_gain() -> None:
    found = Score(best=_standing("L3", 36), out_of_the_box=_standing("L0", 0))
    assert found.segments() == [("gain", 0, 100)]
    assert found.lead() == (
        "Out of the box you get nothing. With OpenTelemetry instrumentation you get to "
        '<span class="hl">100</span>.'
    )


def test_a_winner_out_of_the_box_is_all_neutral() -> None:
    found = Score(best=_standing("L0", 26), out_of_the_box=_standing("L0", 26))
    assert found.gain == 0
    assert found.segments() == [("base", 0, 72)]
    assert found.lead() == 'It works out of the box: <span class="hl">72</span>. Nothing to add.'


def test_out_of_the_box_not_measured_has_no_neutral_segment_and_a_dashed_track() -> None:
    found = Score(best=_standing("L3", 33), out_of_the_box=None)
    assert found.segments() == [("gain", 0, 92)]
    assert found.title().endswith("Out of the box: not measured.")
    assert found.lead().startswith("Out of the box: not measured. With OpenTelemetry")
    assert 'class="track dashed"' in ring(found)


def test_no_verdict_is_an_empty_track_without_a_number() -> None:
    found = Score(best=None, out_of_the_box=_standing("L0", 0))
    assert found.segments() == []
    assert found.best_percent is None
    assert found.title() == "No telemetry measured in any setup."
    assert found.lead() == "No telemetry measured in any setup."
    drawn = ring(found)
    assert "<text" not in drawn
    assert 'class="track"' in drawn


def test_a_winner_outside_the_process_scores_as_usual_with_an_in_process_best() -> None:
    entries = [e for e in load_results(RESULTS) if e.subject_id == "anthropic-node"]
    found = score(entries)
    assert found.best is not None
    assert (found.best.layer, found.best_percent, found.base_percent) == ("OBI", 83, 73)
    inside = in_process(entries)
    assert inside is not None
    assert (inside.winner.layer, inside.winner.capability) == ("L0", 79)


def test_a_pre_release_winner_scores_as_usual() -> None:
    entries = [e for e in load_results(RESULTS) if e.subject_id == "openai-python"]
    found = score(entries)
    assert found.best is not None
    assert (found.best.layer, found.best_percent, found.gain) == ("L3", 100, 100)


def test_different_scored_totals_show_the_percent_and_the_counts() -> None:
    entries = [e for e in load_results(RESULTS) if e.subject_id == "bedrock-python"]
    found = score(entries)
    assert found.best is not None
    assert (found.best.capability, found.best.capability_of, found.best_percent) == (65, 67, 97)
    assert "65 of 67 checks" in found.title()


def test_tiny_segments_stay_visible() -> None:
    found = Score(best=_standing("L3", 2), out_of_the_box=_standing("L0", 1))
    assert all(length > 0 for _, _, length in found.segments())


def test_the_gain_is_never_negative_for_the_committed_results() -> None:
    entries = load_results(RESULTS)
    numbers = {}
    for subject in sorted({e.subject_id for e in entries}):
        found = score([e for e in entries if e.subject_id == subject])
        assert found.gain >= 0, subject
        numbers[subject] = (found.base_percent, found.best_percent)
    # Under rubric 2, as percent: out of the box, then the best setup.
    assert numbers == {
        "anthropic-node": (73, 83),
        "anthropic-python": (73, 85),
        "azure-openai-python": (0, 95),
        "bedrock-java": (0, 94),
        "bedrock-node": (0, 91),
        "bedrock-python": (0, 97),
        "gemini-python": (0, 70),
        "langchain-python": (0, 98),
        "langgraph-python": (0, 81),
        "openai-agents-node": (0, 81),
        "openai-agents-python": (0, 94),
        "openai-java": (0, 81),
        "openai-node": (0, 81),
        "openai-python": (0, 100),
        "pydantic-ai-python": (0, 90),
        "spring-ai-java": (75, 76),
        "vercel-ai-node": (0, 92),
    }
