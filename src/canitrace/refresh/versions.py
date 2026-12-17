"""Ordering and pre-release rules for the three registries' version strings (ADR-0017).

Each registry has its own scheme: PEP 440 on PyPI, semantic versioning on npm and Maven's
qualifiers on Maven Central. The keys below are what the refresh needs from them, newest
release and pre-release or not, not complete implementations: a version a key cannot parse is
left out of the comparison (``None``).
"""

import math
import re
from typing import Any

Key = tuple[Any, ...]

_PEP440 = re.compile(
    r"""^v?(?:(?P<epoch>\d+)!)?(?P<release>\d+(?:\.\d+)*)
    (?:[-_.]?(?P<pre>a|alpha|b|beta|c|rc|pre|preview)[-_.]?(?P<pre_n>\d*))?
    (?:-(?P<post_implicit>\d+)|[-_.]?(?:post|rev|r)[-_.]?(?P<post_n>\d*))?
    (?:[-_.]?dev[-_.]?(?P<dev_n>\d*))?
    (?:\+[a-z0-9.]+)?$""",
    re.IGNORECASE | re.VERBOSE,
)
_PEP440_PHASE = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}

_SEMVER = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+.*)?$"
)

_MAVEN_TOKEN = re.compile(r"\d+|[A-Za-z]+")
_MAVEN_QUALIFIERS = {
    "alpha": 1,
    "a": 1,
    "beta": 2,
    "b": 2,
    "milestone": 3,
    "m": 3,
    "rc": 4,
    "cr": 4,
    "snapshot": 5,
    "": 6,
    "ga": 6,
    "final": 6,
    "release": 6,
    "sp": 7,
}
_MAVEN_RELEASE = 6
_MAVEN_PRE = re.compile(
    r"(?:^|[.-])(?:alpha|beta|a|b|m|milestone|rc|cr|snapshot|preview|ea|dev)(?:[.-]?\d+)?(?:$|[.-])",
    re.IGNORECASE,
)


def _pep440_key(version: str) -> Key | None:
    match = _PEP440.match(version.strip())
    if match is None:
        return None
    release = [int(part) for part in match["release"].split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    post = match["post_implicit"] or match["post_n"]
    has_post = match["post_implicit"] is not None or match["post_n"] is not None
    has_dev = match["dev_n"] is not None
    if match["pre"]:
        pre: tuple[float, int] = (_PEP440_PHASE[match["pre"].lower()], int(match["pre_n"] or 0))
    elif has_dev and not has_post:
        pre = (-math.inf, 0)
    else:
        pre = (math.inf, 0)
    return (
        int(match["epoch"] or 0),
        tuple(release),
        pre,
        int(post or 0) if has_post else -1,
        int(match["dev_n"] or 0) if has_dev else math.inf,
    )


def _semver_key(version: str) -> Key | None:
    match = _SEMVER.match(version.strip())
    if match is None:
        return None
    core = (int(match["major"]), int(match["minor"]), int(match["patch"]))
    if match["pre"] is None:
        return (core, 1, ())
    identifiers = tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part) for part in match["pre"].split(".")
    )
    return (core, 0, identifiers)


def _maven_key(version: str) -> Key | None:
    text = version.strip()
    numbers: list[int] = []
    rest = text
    match = re.match(r"^(\d+(?:\.\d+)*)", text)
    if match is None:
        return None
    numbers = [int(part) for part in match[1].split(".")]
    rest = text[match.end() :]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    tokens = _MAVEN_TOKEN.findall(rest)
    qualifier = next((t.lower() for t in tokens if not t.isdigit()), "")
    trailing = tuple(int(t) for t in tokens if t.isdigit())
    rank = _MAVEN_QUALIFIERS.get(qualifier, _MAVEN_RELEASE)
    unknown = "" if qualifier in _MAVEN_QUALIFIERS else qualifier
    return (tuple(numbers), rank, unknown, trailing)


def version_key(ecosystem: str, version: str) -> Key | None:
    """A sort key for ``version`` in its registry's scheme; ``None`` if it does not parse."""
    if ecosystem == "pypi":
        return _pep440_key(version)
    if ecosystem == "npm":
        return _semver_key(version)
    if ecosystem == "maven":
        return _maven_key(version)
    raise ValueError(f"no version scheme for ecosystem {ecosystem!r}")


def is_prerelease(ecosystem: str, version: str) -> bool:
    """Whether ``version`` is an alpha, beta, milestone, release candidate, dev or snapshot."""
    if ecosystem == "pypi":
        match = _PEP440.match(version.strip())
        return bool(match and (match["pre"] or match["dev_n"] is not None))
    if ecosystem == "npm":
        match = _SEMVER.match(version.strip())
        return bool(match and match["pre"])
    if ecosystem == "maven":
        return bool(_MAVEN_PRE.search(version.strip()))
    raise ValueError(f"no version scheme for ecosystem {ecosystem!r}")
