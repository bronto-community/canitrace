"""Checks summed over a setup's scenarios: what a reader gets, what is missing, and how setups
compare check by check (ADR-0027, levels 2 and 3)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from canitrace.results import Entry
from canitrace.rubric import load_rubric

Scenario = tuple[str, int]

AREAS = (
    ("span", "Spans"),
    ("call", "Call attributes"),
    ("usage", "Token usage"),
    ("error", "Errors"),
    ("metric", "Metrics"),
    ("agent", "Agent span"),
    ("tool", "Tool spans"),
    ("dup", "Duplicates"),
    ("resource", "Service"),
    ("scope", "Instrumentation scope"),
)
"""Areas of the rubric in the order pages show them, with their names. Rubric 1 has the first
five; rubric 2 adds the agent and tool checks of ADR-0033, ADR-0031's duplicate checks and issue
#29's identity checks."""
AREA_TITLES = dict(AREAS)

AREA_ICONS = {
    "span": ("span", "ic-span"),
    "call": ("call", "ic-call"),
    "usage": ("usage", "ic-usage"),
    "error": ("error", "ic-error"),
    "metric": ("metric", "ic-metric"),
    "agent": ("agent", "ic-span"),
    "tool": ("tool", "ic-span"),
    "dup": ("copy", "ic-error"),
    "resource": ("app", "ic-call"),
    "scope": ("signals", "ic-call"),
}
"""Each area's icon and colour class; the first five areas have an icon and colour of their own
name."""


def area_icon(prefix: str) -> tuple[str, str]:
    """The icon and colour class of an area; an unknown area gets the span's."""
    return AREA_ICONS.get(prefix, AREA_ICONS["span"])


def semconv_text(rubrics: Iterable[str], targets: Iterable[str]) -> str:
    """The semantic conventions the results were scored against, with the other versions their
    rubrics also read (ADR-0033): "1.41.0", or "genai-0.1.0 (also reads 1.41.0)"."""
    versions = set(targets)
    also = sorted({v for r in set(rubrics) for v in load_rubric(r).get("semconv_also", [])})
    also = [v for v in also if v not in versions]
    text = ", ".join(sorted(versions))
    return f"{text} (also reads {', '.join(also)})" if also else text


def area(check_id: str) -> str:
    return check_id.split(".", 1)[0]


def check_order(check_id: str) -> tuple[int, str]:
    names = [a for a, _ in AREAS]
    prefix = area(check_id)
    return (names.index(prefix) if prefix in names else len(names), check_id)


def titles(entries: Sequence[Entry]) -> dict[str, str]:
    """Each check's title in the rubrics the entries were scored with."""
    found: dict[str, str] = {}
    for rubric in sorted({e.result["inputs"]["rubric"] for e in entries}):
        for check in load_rubric(rubric)["checks"]:
            found.setdefault(check["id"], check["title"])
    return found


@dataclass(frozen=True)
class Summed:
    """One check at one setup, over the scenarios it applies to."""

    check: str
    title: str
    outcomes: tuple[tuple[Scenario, str, str], ...]
    """Per scenario it is scored in: the capability outcome and the observed note."""

    @property
    def passed(self) -> int:
        return sum(outcome == "pass" for _, outcome, _ in self.outcomes)

    @property
    def scored(self) -> int:
        return len(self.outcomes)

    @property
    def everywhere(self) -> bool:
        return self.scored > 0 and self.passed == self.scored


def summed(entries: Sequence[Entry]) -> list[Summed]:
    """The checks of one setup's entries in page order, capability only; a check not applicable
    in a scenario is not scored there, and one applicable nowhere is left out."""
    names = titles(entries)
    outcomes: dict[str, list[tuple[Scenario, str, str]]] = {}
    for entry in sorted(entries, key=lambda e: e.scenario):
        for check in entry.result["checks"]:
            capability = check["capability"]
            if capability["outcome"] == "not_applicable":
                outcomes.setdefault(check["id"], [])
                continue
            outcomes.setdefault(check["id"], []).append(
                (entry.scenario, capability["outcome"], capability.get("observed", ""))
            )
    return [
        Summed(check, names.get(check, check), tuple(found))
        for check, found in sorted(outcomes.items(), key=lambda item: check_order(item[0]))
        if found
    ]


def scenario_name(scenario: Scenario, scenarios: Sequence[Scenario]) -> str:
    """A scenario as pages name it in a sentence: its id, with the version only when the subject
    has more than one version of it."""
    if sum(s[0] == scenario[0] for s in scenarios) > 1:
        return f"{scenario[0]} v{scenario[1]}"
    return scenario[0]


GAP_WORDS = {
    "fail": "there, but wrong in",
    "missing": "not there in",
    "flaky": "the runs disagree in",
    "error": "could not be checked in",
}


def gap_note(found: Summed, scenarios: Sequence[Scenario]) -> str:
    """Why a check is a gap, as plain text: per outcome and note, the scenarios it happened in.
    Observed notes describe untrusted telemetry; the caller escapes the text."""
    groups: dict[tuple[str, str], list[str]] = {}
    for scenario, outcome, observed in found.outcomes:
        if outcome == "pass":
            continue
        groups.setdefault((outcome, observed), []).append(scenario_name(scenario, scenarios))
    parts: list[str] = []
    for (outcome, observed), names in groups.items():
        text = f"{GAP_WORDS.get(outcome, outcome)} {', '.join(names)}"
        parts.append(f"{text}: {observed}" if observed else text)
    return "; ".join(parts)


def no_telemetry(entries: Sequence[Entry]) -> bool:
    """Nothing at all: every scored check is missing on both axes."""
    for entry in entries:
        for check in entry.result["checks"]:
            for axis in ("capability", "conformance"):
                outcome = check[axis]["outcome"] if check[axis] else "not_applicable"
                if outcome not in ("missing", "not_applicable"):
                    return False
    return True
