"""Selecting the docker tests by catalogue subject, so CI runs one job per subject (ADR-0012).

A test belongs to a subject when it is parametrized with ``subject``. ``--subject <id>`` keeps
only the tests of that subject; ``--without-subjects`` keeps only the tests of no subject (the
runner and the probe). Both deselect the rest, so a subject with no tests selects nothing and
pytest fails with exit code 5.
"""

import pytest

from canitrace.catalogue import subject_ids


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("canitrace")
    group.addoption(
        "--subject",
        metavar="ID",
        help="run only the tests of this catalogue subject",
    )
    group.addoption(
        "--without-subjects",
        action="store_true",
        help="run only the tests that belong to no catalogue subject",
    )


def pytest_configure(config: pytest.Config) -> None:
    subject = config.getoption("subject")
    if subject is not None and config.getoption("without_subjects"):
        raise pytest.UsageError("--subject and --without-subjects exclude each other")
    if subject is not None and subject not in subject_ids():
        raise pytest.UsageError(f"--subject {subject!r} is not in the catalogue")


def _subject(item: pytest.Item) -> str | None:
    callspec = getattr(item, "callspec", None)
    return None if callspec is None else callspec.params.get("subject")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    subject = config.getoption("subject")
    if config.getoption("without_subjects"):
        subject = None
    elif subject is None:
        return
    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        (keep if _subject(item) == subject else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
