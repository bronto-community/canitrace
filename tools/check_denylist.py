"""Fail if a file contains a term from a private denylist.

The denylist holds names that must never appear in this public repository (for example
companies the maintainers talk to). It exists only on maintainers' machines, in
``~/.config/canitrace/denylist.txt`` or the file named by ``CANITRACE_DENYLIST``, and is never
stored in the repository or in CI. Hits are reported as ``file:line`` only, so output can be
shared without repeating the term.

Without a denylist the check passes with a warning.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

DEFAULT_PATH = Path.home() / ".config" / "canitrace" / "denylist.txt"


def load_terms(path: Path) -> list[str]:
    """One term per line; blank lines and lines starting with ``#`` are ignored."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [s for line in lines if (s := line.strip()) and not s.startswith("#")]


def compile_terms(terms: Iterable[str]) -> re.Pattern[str] | None:
    escaped = [re.escape(t) for t in terms]
    if not escaped:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(escaped) + r")(?!\w)", re.IGNORECASE)


def find_hits(pattern: re.Pattern[str], files: Iterable[Path]) -> list[tuple[Path, int]]:
    hits: list[tuple[Path, int]] = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue
        hits.extend(
            (file, n) for n, line in enumerate(text.splitlines(), 1) if pattern.search(line)
        )
    return hits


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [Path(p) for p in out.split("\0") if p]


def main(argv: Sequence[str]) -> int:
    path = Path(os.environ.get("CANITRACE_DENYLIST", DEFAULT_PATH))
    if not path.is_file():
        print(f"denylist: no list at {path}, check skipped", file=sys.stderr)
        return 0
    pattern = compile_terms(load_terms(path))
    if pattern is None:
        return 0
    files = [Path(a) for a in argv] if argv else tracked_files()
    hits = find_hits(pattern, files)
    for file, line in hits:
        print(f"{file}:{line}: contains a denylisted term", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
