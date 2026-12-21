"""When a measurement counts as stale (ADR-0035).

A subject's measurement is stale after ``stale_after``: its oldest run's date
(``measured.from``) plus ``STALE_DAYS``. The date is all the documents carry, so they stay free
of a build time and byte-identical for the same results (ADR-0014); a reader with a clock
compares it with today. Pages are marked against ``as_of``, a date the build is given: the
commit date in CI, or by default the newest run in the results tree, never the clock.
"""

from collections.abc import Iterable
from datetime import date, timedelta

STALE_DAYS = 90
"""How long a measurement counts as current, from its oldest run."""


def stale_after(measured_from: str) -> str:
    """The last day on which a measurement whose oldest run is ``measured_from`` is current."""
    return (date.fromisoformat(measured_from) + timedelta(days=STALE_DAYS)).isoformat()


def is_stale(measured_from: str, as_of: str) -> bool:
    """Whether the measurement is stale on ``as_of`` (both ``YYYY-MM-DD``)."""
    return date.fromisoformat(as_of) > date.fromisoformat(stale_after(measured_from))


def default_as_of(days: Iterable[str]) -> str:
    """The build's reference date without one given: the newest of the runs' dates."""
    return max(days)


def check_as_of(value: str) -> str:
    """``value`` if it is a ``YYYY-MM-DD`` date; raises ValueError otherwise."""
    try:
        valid = len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{value!r} is not a date of the form YYYY-MM-DD")
    return value
