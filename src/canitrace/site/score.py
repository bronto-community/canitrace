"""The capability score and its ring (ADR-0027, section 2).

One number per subject: the share of capability checks that pass, summed over the subject's
scenarios, which is the sum the verdict ranks by (ADR-0020). Out of the box is L0's score, best
is the verdict winner's, and the gain is the difference, which is never negative: the winner has
the most capability passes of the compared layers, L0 is one of them when it is compared, and
every compared layer has the same scored total.

The edge cases, each a row of ADR-0027's table:

- L0 has no telemetry: the ring is all gain.
- The winner is L0: all neutral, no gain.
- L0 is not measured on every scenario: no neutral segment, a dashed track.
- No verdict (nothing passes): an empty track and no number.
- The winner runs outside the process (OBI), or adds a pre-release package: the ring as usual.
- Different scored totals: the percent, with the counts in the ring's title.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass

from canitrace.results import Entry
from canitrace.site.setups import OUT_OF_THE_BOX, outside, setup
from canitrace.site.verdict import Standing, Verdict, standing, verdict

GAP = 1.4
"""Space between the neutral and the accent segment, in percent of the circle."""
MIN_SEGMENT = 0.6
"""The shortest segment drawn, so that 1 of 36 still shows."""


def percent(passed: int, scored: int) -> int:
    """``round(100 * passed / scored)``, half up, except that it is 100 only when every check
    passes and 0 only when none does: 35 of 36 is 97, 1 of 36 is 3, 199 of 200 is 99."""
    if scored <= 0 or not 0 <= passed <= scored:
        raise ValueError(f"{passed} of {scored} is not a score")
    if passed == scored:
        return 100
    if passed == 0:
        return 0
    return min(99, max(1, (200 * passed + scored) // (2 * scored)))


@dataclass(frozen=True)
class Score:
    """How far a subject gets: out of the box, with the best setup, and the gain between."""

    best: Standing | None
    """The verdict winner's standing; None without a verdict."""
    out_of_the_box: Standing | None
    """L0's standing; None when L0 is not measured on every scenario."""

    @property
    def best_percent(self) -> int | None:
        return None if self.best is None else percent(self.best.capability, self.best.capability_of)

    @property
    def base_percent(self) -> int | None:
        found = self.out_of_the_box
        return None if found is None else percent(found.capability, found.capability_of)

    @property
    def gain(self) -> int:
        best, base = self.best_percent, self.base_percent
        if best is None:
            return 0
        return best - (base or 0)

    @property
    def works_out_of_the_box(self) -> bool:
        return self.best is not None and self.best.layer == OUT_OF_THE_BOX

    def segments(self) -> list[tuple[str, float, float]]:
        """The ring's coloured arcs as (class, start, length), in percent of the circle from the
        top, clockwise. ``base`` is out of the box, ``gain`` what the best setup adds."""
        best, base = self.best_percent, self.base_percent
        if best is None or best == 0:
            return []
        if not base:
            return [("gain", 0, best)]
        if best == base:
            return [("base", 0, base)]
        closing = GAP if best == 100 else 0
        return [
            ("base", 0, max(MIN_SEGMENT, base - GAP)),
            ("gain", base, max(MIN_SEGMENT, best - base - closing)),
        ]

    def title(self) -> str:
        """The ring's tooltip: the score and the counts it comes from."""
        if self.best is None:
            return "No telemetry measured in any setup."
        best = self.best
        text = (
            f"{self.best_percent} of 100: {best.capability} of {best.capability_of} checks with "
            "the best setup."
        )
        base = self.out_of_the_box
        if base is None:
            return f"{text} Out of the box: not measured."
        return (
            f"{text} Out of the box: {base.capability} of {base.capability_of} "
            f"({self.base_percent})."
        )

    def lead(self) -> str:
        """One sentence, as HTML: where a reader starts and how far the best setup gets them."""
        best, base = self.best_percent, self.base_percent
        if self.best is None or best is None:
            return "No telemetry measured in any setup."
        reach = (
            f'{html.escape(setup(self.best.layer).lead)} you get to <span class="hl">{best}</span>.'
        )
        if self.works_out_of_the_box:
            return f'It works out of the box: <span class="hl">{best}</span>. Nothing to add.'
        if base is None:
            return f"Out of the box: not measured. {reach}"
        if base == 0:
            return f"Out of the box you get nothing. {reach}"
        return f"Out of the box you get <b>{base}</b>. {reach}"


def _l0(entries: Sequence[Entry]) -> Standing | None:
    """L0's standing, when it is measured on every scenario of the subject."""
    scenarios = {e.scenario for e in entries}
    found = [e for e in entries if e.layer == OUT_OF_THE_BOX]
    if not found or {e.scenario for e in found} != scenarios:
        return None
    return standing(OUT_OF_THE_BOX, found)


def score(entries: Sequence[Entry], found: Verdict | None = None) -> Score:
    """The score of one subject's entries; ``found`` is their verdict, if already computed."""
    winner = (found if found is not None else verdict(entries)) if entries else None
    return Score(best=winner.winner if winner else None, out_of_the_box=_l0(entries))


def in_process(entries: Sequence[Entry]) -> Verdict | None:
    """The verdict without the setups that run outside the process: the best a reader gets
    without a sidecar (ADR-0027, decision 1)."""
    return verdict([e for e in entries if not outside(e.layer)])
