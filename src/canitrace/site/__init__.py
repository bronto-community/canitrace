"""The static site: pages built from the committed results only (ADR-0014).

``build`` reads the results tree (``canitrace.results``), the packaged rubric and the packaged
scenarios those results name, and nothing else: no raw evidence, no clock, no network. The same
tree and evidence URL always give byte-identical pages. ``write`` puts them in a directory that
works from ``file://``: plain HTML with inline CSS, relative links (and, with an evidence URL,
links to evidence bundles), no scripts and nothing fetched.
"""

import shutil
from collections.abc import Mapping
from pathlib import Path

from canitrace.results import load_results
from canitrace.site.pages import render

MARKER = ".canitrace-site"
"""An empty file marking a directory as a built site, so that a rebuild may replace it."""


class SiteError(RuntimeError):
    """The site could not be written."""


def build(results: Path, evidence_url: str | None = None) -> dict[str, bytes]:
    """Every page by its relative path. Raises ResultsError for an invalid results tree.

    ``evidence_url`` is where release assets are downloaded from, for example
    ``https://github.com/OWNER/NAME/releases/download``; with it, evidence digests link to their
    bundles (ADR-0024). Nothing is fetched from it.
    """
    if evidence_url is not None and (
        not evidence_url.startswith("https://") or evidence_url.endswith("/")
    ):
        raise SiteError(f"{evidence_url!r}: the evidence URL must be https:// without a final /")
    return render(load_results(results), evidence_url)


def write(pages: Mapping[str, bytes], out: Path) -> None:
    """Write the pages into ``out``, replacing an earlier build but nothing else."""
    if out.exists():
        if not out.is_dir():
            raise SiteError(f"{out} is not a directory")
        if any(out.iterdir()) and not (out / MARKER).is_file():
            raise SiteError(f"{out} is not empty and holds no built site; not replacing it")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_bytes(b"")
    for name, data in sorted(pages.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
