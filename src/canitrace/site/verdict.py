"""Which layer of a subject gives the best telemetry, from its committed results (ADR-0020).

The rule, applied to one subject:

1. Only layers measured on every scenario the subject has results for (same id and version) are
   compared, so a layer cannot win, or lose, by having fewer scenarios measured. The others are
   listed as not compared.
2. The layer with the most capability passes, summed over those scenarios, wins. Only ``pass``
   counts; ``fail``, ``missing``, ``flaky``, ``error`` and ``not_applicable`` do not.
3. A tie goes to the layer with more conformance passes.
4. A tie on both goes to the layer earliest in ``LAYER_PREFERENCE``: native first, then the
   vendor's instrumentation, then OpenTelemetry's.

There is no verdict when no layer is measured on every scenario or when no compared layer passes
a single capability check. The winner is pre-release when a package it adds is, or when one of
its scenarios runs an API the subject declares beta (ADR-0033). The same results always give the
same verdict: nothing here reads anything but the entries and the declared beta APIs.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from canitrace.results import Entry

Doc = dict[str, Any]
Scenario = tuple[str, int]

LAYER_PREFERENCE = ("L0", "L1", "L2", "L3", "L3-auto", "OBI")
"""Layer ids in the order a tie on both counts is broken, earliest first.

Native (L0, L1) before the vendor's own instrumentation (L2) before OpenTelemetry instrumentation
(L3). A new layer is placed here when it is added: the zero-code ("auto") variant of L3 goes
right after L3 and before OBI (eBPF instrumentation outside the process). An id not listed ranks
after every listed one, by id; a test keeps every committed layer listed.
"""

# A PEP 440 pre-release or development release (1.3b0, 0.67b1, 2.0rc1, 1.0.dev3), or a
# SemVer pre-release (1.0.0-beta.1); a local version (+...) or a post release is not one.
PRE_RELEASE = re.compile(
    r"\d[-_.]?(?:a|alpha|b|beta|c|rc|pre|preview|dev)(?:[-_.]?\d+)?(?![a-z])", re.IGNORECASE
)


@dataclass(frozen=True)
class Standing:
    """A layer's passes summed over the compared scenarios, and the checks scored on each axis."""

    layer: str
    capability: int
    capability_of: int
    conformance: int
    conformance_of: int

    def key(self) -> tuple[int, int, int, str]:
        """Sort key: best first."""
        return (-self.capability, -self.conformance, *preference(self.layer))


@dataclass(frozen=True)
class Verdict:
    """The winning layer of a subject, how it won and what it installs."""

    winner: Standing
    runner_up: Standing | None
    decided_by: str
    """``capability``, ``conformance`` or ``preference``; ``only`` with a single compared layer."""
    scenarios: tuple[Scenario, ...]
    not_compared: tuple[str, ...]
    native: bool
    """The winning layer adds no packages: its telemetry is built into the subject."""
    packages: tuple[Doc, ...]
    """The packages the winning layer adds; for a native layer, the subject's own package."""
    pre_release: tuple[Doc, ...]
    """Those of ``packages`` whose version is a pre-release."""
    beta: tuple[tuple[str, str], ...] = ()
    """The compared scenarios whose driver uses a beta API, with that API (ADR-0033)."""

    @property
    def is_pre_release(self) -> bool:
        """Whether the winner is flagged as a pre-release: a pre-release package or a beta API."""
        return bool(self.pre_release or self.beta)


def preference(layer: str) -> tuple[int, str]:
    if layer in LAYER_PREFERENCE:
        return (LAYER_PREFERENCE.index(layer), "")
    return (len(LAYER_PREFERENCE), layer)


def is_pre_release(version: str) -> bool:
    return PRE_RELEASE.search(version) is not None


def passes(result: Doc, axis: str) -> tuple[int, int]:
    """Passes and scored checks on one axis of a result; not-applicable checks are not scored."""
    count = scored = 0
    for check in result["checks"]:
        outcome = check[axis]["outcome"] if check[axis] else None
        if outcome is None or outcome == "not_applicable":
            continue
        count += outcome == "pass"
        scored += 1
    return count, scored


def standing(layer: str, entries: Sequence[Entry]) -> Standing:
    cap = cap_of = conf = conf_of = 0
    for entry in entries:
        count, scored = passes(entry.result, "capability")
        cap, cap_of = cap + count, cap_of + scored
        count, scored = passes(entry.result, "conformance")
        conf, conf_of = conf + count, conf_of + scored
    return Standing(layer, cap, cap_of, conf, conf_of)


def _adds_nothing(entries: Sequence[Entry]) -> bool:
    return all(not m["layer"]["packages"] for e in entries for m in e.manifests)


def _packages(entries: Sequence[Entry]) -> tuple[Doc, ...]:
    found: dict[tuple[str, str, str], Doc] = {}
    for entry in entries:
        for manifest in entry.manifests:
            packages = cast(list[Doc], manifest["layer"]["packages"]) or [
                cast(Doc, manifest["subject"]["package"])
            ]
            for package in packages:
                found[(package["ecosystem"], package["name"], package["version"])] = package
    return tuple(found[k] for k in sorted(found))


def verdict(entries: Sequence[Entry], beta: Mapping[str, str] | None = None) -> Verdict | None:
    """The verdict for one subject's entries, or None when there is none. ``beta`` is the
    subject's declared beta APIs by scenario id (``Subject.beta``)."""
    scenarios = tuple(sorted({e.scenario for e in entries}))
    by_layer: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.layer, e.scenario)):
        by_layer.setdefault(entry.layer, []).append(entry)
    compared = {
        layer: group
        for layer, group in by_layer.items()
        if tuple(sorted(e.scenario for e in group)) == scenarios
    }
    not_compared = tuple(sorted(set(by_layer) - set(compared), key=preference))
    ranked = sorted((standing(layer, group) for layer, group in compared.items()), key=Standing.key)
    if not ranked or ranked[0].capability == 0:
        return None
    winner = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    if runner_up is None:
        decided_by = "only"
    elif winner.capability != runner_up.capability:
        decided_by = "capability"
    elif winner.conformance != runner_up.conformance:
        decided_by = "conformance"
    else:
        decided_by = "preference"
    packages = _packages(compared[winner.layer])
    return Verdict(
        winner=winner,
        runner_up=runner_up,
        decided_by=decided_by,
        scenarios=scenarios,
        not_compared=not_compared,
        native=_adds_nothing(compared[winner.layer]),
        packages=packages,
        pre_release=tuple(p for p in packages if is_pre_release(p["version"])),
        beta=tuple(
            sorted((s, api) for s, api in (beta or {}).items() if s in {i for i, _ in scenarios})
        ),
    )
