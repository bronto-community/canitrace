"""Text edits of the files that declare a subject's versions (ADR-0017).

Every edit changes one version string in place and leaves the rest of the file, comments and
layout included, byte for byte. An edit that finds nothing to change says so instead of writing,
so a file whose layout the tool does not know is reported, not silently left behind.
"""

import re
from collections.abc import Mapping

from canitrace.catalogue import normalise


class EditError(ValueError):
    """A version could not be found where the tool expects it."""


_HEADER = re.compile(r"^\[\[?\s*(?P<name>[^\]]+?)\s*\]\]?")
_INLINE_NAME = re.compile(r'\bname\s*=\s*"(?P<name>[^"]+)"')
_INLINE_VERSION = re.compile(r'(?P<lead>\bversion\s*=\s*")(?P<version>[^"]*)"')


def _header_layer(line: str) -> str:
    """The layer a ``[layers.<id>]`` or ``[layers.<id>.config]`` header opens; "" otherwise."""
    match = _HEADER.match(line)
    if match is None or line.startswith("[["):
        return ""
    parts = [part.strip().strip('"') for part in match["name"].split(".")]
    return parts[1] if len(parts) >= 2 and parts[0] == "layers" else ""


def set_declared_versions(text: str, changes: Mapping[tuple[str | None, str], str]) -> str:
    """``subject.toml`` with declared versions replaced.

    ``changes`` maps ``(layer, package name)`` to the new version; layer ``None`` is the
    subject's own ``package``. Each package is an inline table on one line, the catalogue's
    layout, so the version is replaced on the line that names the package in that section.
    """
    pending = dict(changes)
    section: str | None = None
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("["):
            section = _header_layer(stripped)
            continue
        name = _INLINE_NAME.search(line)
        version = _INLINE_VERSION.search(line)
        if name is None or version is None:
            continue
        if section is None and stripped.startswith("package"):
            key: tuple[str | None, str] = (None, name["name"])
        elif section:
            key = (section, name["name"])
        else:
            continue
        if key in pending:
            new = pending.pop(key)
            lines[index] = (
                f"{line[: version.start('version')]}{new}{line[version.end('version') :]}"
            )
    if pending:
        missing = ", ".join(
            f"{layer or 'package'}: {name}"
            for layer, name in sorted(pending, key=lambda k: (k[0] or "", k[1]))
        )
        raise EditError(f"no declaration of {missing} in subject.toml")
    return "".join(lines)


_REQUIREMENT_PIN = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*(?P<version>[^\s;#\\]+)"
)


def set_requirement_pin(text: str, name: str, version: str) -> tuple[str, bool]:
    """A ``requirements.in`` with ``name==...`` pinned to ``version``; whether a pin was found."""
    found = False
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = _REQUIREMENT_PIN.match(line)
        if match and normalise(match["name"]) == normalise(name):
            lines[index] = (
                f"{line[: match.start('version')]}{version}{line[match.end('version') :]}"
            )
            found = True
    return "".join(lines), found


def set_npm_dependency(text: str, name: str, version: str) -> tuple[str, bool]:
    """A ``package.json`` with dependency ``name`` set to the exact ``version``."""
    pattern = re.compile(r'("' + re.escape(name) + r'"\s*:\s*")([^"]*)(")')
    new, count = pattern.subn(lambda m: f"{m[1]}{version}{m[3]}", text)
    return new, count > 0


def set_gradle_version(text: str, name: str, old: str, new: str) -> tuple[str, bool]:
    """A ``build.gradle.kts`` with ``group:artifact`` moved from ``old`` to ``new``.

    The version is either on the dependency itself (``"group:artifact:old"``) or, for a module
    a BOM manages, on a BOM of the same group released with it (``platform("group:bom:old")``,
    as the AWS SDK and Spring AI BOMs are). Anything else is not edited.
    """
    direct = f'"{name}:{old}"'
    if direct in text:
        return text.replace(direct, f'"{name}:{new}"'), True
    group = name.split(":", 1)[0]
    bom = re.compile(
        r'(platform\(\s*"' + re.escape(group) + r':[^":]+:)' + re.escape(old) + r'("\s*\))'
    )
    edited, count = bom.subn(lambda m: f"{m[1]}{new}{m[2]}", text)
    return edited, count > 0
