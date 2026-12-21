"""The static site: pages built from the committed results and the catalogue (ADR-0014, ADR-0027).

``build`` reads the results tree (``canitrace.results``), the packaged rubric and the packaged
scenarios those results name, and the catalogue entries of the subjects they are for: no raw
evidence, no clock, no network. It refuses a catalogue entry whose packages, lock digests or
recorded setup differ from the run manifests it is shown with, and a recipe that does not fit
its schema (``canitrace.site.recipe``), or an index that does not fit its own
(``canitrace.site.agents``). The same inputs always give byte-identical files. ``write`` puts
them in a directory that works from ``file://``: plain HTML with inline CSS, relative links
(and, with an evidence URL, links to evidence bundles), the vendored fonts, the files for coding
agents, and only the start page's two small scripts (ADR-0014, amended).
"""

import hashlib
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from canitrace.catalogue import CATALOGUE_DIR, Subject, load_subject
from canitrace.results import Entry, load_results
from canitrace.site.fresh import check_as_of
from canitrace.site.pages import render
from canitrace.site.recipe import RecipeError

MARKER = ".canitrace-site"
"""An empty file marking a directory as a built site, so that a rebuild may replace it."""


class SiteError(RuntimeError):
    """The site could not be written."""


def _url(name: str, value: str | None) -> None:
    if value is not None and (not value.startswith("https://") or value.endswith("/")):
        raise SiteError(f"{value!r}: the {name} must be https:// without a final /")


def catalogue_problems(subject: Subject, entries: Sequence[Entry]) -> list[str]:
    """Where the catalogue entry no longer matches the manifests of its results: the subject's
    package, a layer's packages, the SHA-256 of a layer's lock, or, in runs that recorded them
    (ADR-0029), its start command and set-up file."""
    problems: set[str] = set()
    digests: dict[str, str] = {}
    for entry in entries:
        where = f"{entry.subject_id} {entry.layer}"
        layer = subject.layers.get(entry.layer)
        if layer is None:
            problems.add(f"{where}: no such layer in the catalogue")
            continue
        if layer.id not in digests and layer.lock.is_file():
            digests[layer.id] = hashlib.sha256(layer.lock.read_bytes()).hexdigest()
        for manifest in entry.manifests:
            if manifest["subject"]["package"] != subject.package.document():
                problems.add(f"{where}: the subject package differs from the catalogue's")
            if manifest["layer"]["packages"] != [p.document() for p in layer.packages]:
                problems.add(f"{where}: the layer packages differ from the catalogue's")
            if manifest["lock"]["sha256"] != digests.get(layer.id):
                problems.add(f"{where}: the lock differs from the catalogue's")
            measured = manifest["layer"]
            if "start" in measured and (
                measured["start"] != layer.start
                or measured.get("files", []) != [f.document() for f in layer.files]
            ):
                problems.add(
                    f"{where}: the start command or set-up file differs from the catalogue's"
                )
    return sorted(problems)


def build(
    results: Path,
    evidence_url: str | None = None,
    *,
    catalogue: Path = CATALOGUE_DIR,
    base_url: str | None = None,
    as_of: str | None = None,
) -> dict[str, bytes]:
    """Every file of the site by its relative path. Raises ResultsError for an invalid results
    tree, CatalogueError for an invalid catalogue entry and SiteError for one that does not
    match the results.

    ``evidence_url`` is where release assets are downloaded from, for example
    ``https://github.com/OWNER/NAME/releases/download``; with it, evidence digests link to their
    bundles (ADR-0024). ``base_url`` is where the site is served, such as
    ``https://OWNER.github.io/NAME``; the start page's agent prompt, ``llms.txt`` and
    ``instrument.md`` link under it. Nothing is fetched from either. ``as_of`` (``YYYY-MM-DD``)
    is the date subject pages are marked stale against (ADR-0035); without it, the newest run's
    date in the results.
    """
    if as_of is not None:
        try:
            check_as_of(as_of)
        except ValueError as error:
            raise SiteError(f"the as-of date: {error}") from error
    _url("evidence URL", evidence_url)
    _url("base URL", base_url)
    entries = load_results(results)
    by_subject: dict[str, list[Entry]] = {}
    for entry in entries:
        by_subject.setdefault(entry.subject_id, []).append(entry)
    subjects: dict[str, Subject] = {}
    problems: list[str] = []
    for subject_id, group in sorted(by_subject.items()):
        subjects[subject_id] = load_subject(subject_id, catalogue)
        problems += catalogue_problems(subjects[subject_id], group)
    if problems:
        raise SiteError("; ".join(problems))
    try:
        return render(entries, subjects, evidence_url, base_url, as_of)
    except RecipeError as error:
        raise SiteError(str(error)) from error


def write(files: Mapping[str, bytes], out: Path) -> None:
    """Write the files into ``out``, replacing an earlier build but nothing else."""
    if out.exists():
        if not out.is_dir():
            raise SiteError(f"{out} is not a directory")
        if any(out.iterdir()) and not (out / MARKER).is_file():
            raise SiteError(f"{out} is not empty and holds no built site; not replacing it")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / MARKER).write_bytes(b"")
    for name, data in sorted(files.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
