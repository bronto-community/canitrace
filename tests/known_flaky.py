"""Outcomes known to vary between measurements because of a reported upstream bug.

The golden tables pin what a subject emits. A check listed here may take any of its allowed
outcomes, in a committed result or a fresh measurement, and may show up as flaky. Every entry
names the upstream report; remove it when the fix is released and measured.
"""

from typing import Any

# (subject, layer, scenario, check) -> (allowed outcomes, upstream report)
KNOWN_FLAKY: dict[tuple[str, str, str, str], tuple[frozenset[str], str]] = {
    ("langchain-python", "L1", "chat.error", "span.status_error"): (
        frozenset({"pass", "fail", "flaky"}),
        # The span's start and end can be exported in separate batches; the error status is
        # then lost and the span stays OK.
        "https://github.com/langchain-ai/langsmith-python/pull/147",
    ),
    # The same LangSmith exporter, under LangGraph.
    ("langgraph-python", "L1", "chat.error", "span.status_error"): (
        frozenset({"pass", "fail", "flaky"}),
        "https://github.com/langchain-ai/langsmith-python/pull/147",
    ),
}


def mask(subject: str, layer: str, scenario: str, outcomes: dict[str, Any]) -> dict[str, Any]:
    """``outcomes`` with every known-flaky check replaced by a marker, if its outcomes are allowed.

    An outcome outside the allowed set is left as it is, so the comparison still fails.
    """
    masked = dict(outcomes)
    for (s, la, sc, check), (allowed, _) in KNOWN_FLAKY.items():
        if (s, la, sc) != (subject, layer, scenario) or check not in masked:
            continue
        if all(o is None or o in allowed for o in masked[check]):
            masked[check] = "known-flaky"
    return masked


def flaky_unexpected(subject: str, layer: str, scenario: str, flaky: list[str]) -> list[str]:
    """The flaky checks that are not known to be flaky."""
    known = {c for (s, la, sc, c) in KNOWN_FLAKY if (s, la, sc) == (subject, layer, scenario)}
    return [c for c in flaky if c not in known]
