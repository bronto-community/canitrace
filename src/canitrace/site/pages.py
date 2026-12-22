"""Every file of the site, by its path (ADR-0014, ADR-0027).

Level 1 is the start page, level 2 a subject's page, level 3 its setups compared check by check,
level 4 one setup's page with today's matrix, details and provenance. Next to the pages: the
vendored fonts with their licences, the icons' licence, and the files for coding agents
(``canitrace.site.agents``): ``api/v1/`` with one recipe document per subject, the index by
package name and the schemas, ``llms.txt`` and ``instrument.md`` (ADR-0027, Phase 5). A subject's
page and its ``api/v1`` document are built from the same recipe document.

Nothing here reads a clock, the environment or the network, and every collection is walked in a
fixed order, so the same entries and catalogue always give the same bytes.
"""

from collections.abc import Mapping, Sequence
from importlib import resources
from typing import Any

from canitrace.catalogue import Subject
from canitrace.results import Entry
from canitrace.site import agents
from canitrace.site.fresh import default_as_of
from canitrace.site.layer import headline, layer_page
from canitrace.site.markup import (
    INDEX_PAGE,
    esc,
    layer_page_path,
    layers_page_path,
    page,
    site_url,
    subject_page_path,
)
from canitrace.site.recipe import document
from canitrace.site.start import start_page
from canitrace.site.subject import layers_page, subject_page

__all__ = ["INDEX_PAGE", "headline", "render"]

NOT_FOUND_PAGE = "404.html"

ASSETS = (
    "fonts/RadioCanadaBig-wght.woff2",
    "fonts/OFL-RadioCanadaBig.txt",
    "fonts/GeistMono-wght.woff2",
    "fonts/OFL-GeistMono.txt",
    "licenses/lucide.txt",
    "og.png",
    "favicon.svg",
)
"""Files shipped as they are, from ``canitrace/site/assets``."""


def _asset(name: str) -> bytes:
    return resources.files("canitrace.site").joinpath("assets", *name.split("/")).read_bytes()


def not_found_page(base_url: str | None) -> bytes:
    """The page a host serves for an address that does not exist, at any depth, so its links
    and files are absolute when the site's address is known. Search engines are asked to skip it."""
    root = f"{base_url}/" if base_url else ""
    body = (
        '<section class="layer-head rise">\n<h1>Page not found</h1>\n'
        f'<p>There is no page at this address. <a href="{root}{INDEX_PAGE}">All SDKs</a> lists '
        "what canitrace has measured.</p>\n</section>\n"
    )
    return page(
        "Page not found: canitrace",
        root,
        body,
        description="There is no page at this address.",
        base_url=base_url,
        noindex=True,
    )


def robots(base_url: str | None) -> bytes:
    """Every crawler may read every file; the sitemap is named when the site's address is known."""
    lines = ["User-agent: *", "Allow: /"]
    if base_url is not None:
        lines += ["", f"Sitemap: {base_url}/sitemap.xml"]
    return ("\n".join(lines) + "\n").encode("utf-8")


def sitemap(base_url: str, pages: Sequence[str]) -> bytes:
    """The sitemap of every page but the not-found page, under the site's address, in path order."""
    shown = sorted(p for p in pages if p != NOT_FOUND_PAGE)
    urls = "".join(f"<url><loc>{esc(site_url(base_url, p))}</loc></url>\n" for p in shown)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n'
    ).encode()


def render(
    entries: Sequence[Entry],
    subjects: Mapping[str, Subject],
    evidence_url: str | None = None,
    base_url: str | None = None,
    as_of: str | None = None,
) -> dict[str, bytes]:
    """Every file of the site by its path, from the committed result entries and the catalogue
    entries of their subjects.

    With ``evidence_url``, the base under which release assets are downloaded
    (``https://github.com/OWNER/NAME/releases/download``), every evidence digest links to its
    bundle (ADR-0024), in the pages and in each ``api/v1`` document. ``base_url`` is where the
    site is served: the agent prompt, ``llms.txt`` and ``instrument.md`` link under it.
    ``as_of`` is the date subject pages are marked stale against (ADR-0035); by default the
    newest run's date in ``entries``. Documents never depend on it.
    """
    if as_of is None:
        as_of = default_as_of(m["created_at"][:10] for e in entries for m in e.manifests)
    by_subject: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.subject_id, e.layer, e.scenario)):
        by_subject.setdefault(entry.subject_id, []).append(entry)
    shown = {s: subjects[s] for s in by_subject}
    files = {INDEX_PAGE: start_page(shown, by_subject, base_url)}
    documents: dict[str, dict[str, Any]] = {}
    for subject_id, group in by_subject.items():
        subject = subjects[subject_id]
        documents[subject_id] = document(subject, group, evidence_url)
        files[agents.subject_path(subject_id)] = agents.dump(documents[subject_id])
        files[subject_page_path(subject_id)] = subject_page(
            subject, group, documents[subject_id], as_of, base_url
        )
        files[layers_page_path(subject_id)] = layers_page(subject, group, base_url)
        scenarios = sorted({e.scenario for e in group})
        for layer in sorted({e.layer for e in group}):
            files[layer_page_path(subject_id, layer)] = layer_page(
                subject,
                layer,
                [e for e in group if e.layer == layer],
                scenarios,
                evidence_url,
                base_url,
            )
    for name in ASSETS:
        files[name] = _asset(name)
    found = agents.index(documents)
    files[agents.INDEX_PATH] = agents.dump(found)
    for path, name in agents.SCHEMA_FILES.items():
        files[path] = agents.schema_bytes(name)
    files["instrument.md"] = agents.instrument(base_url)
    files["llms.txt"] = agents.llms(documents, found, base_url)
    files[NOT_FOUND_PAGE] = not_found_page(base_url)
    files["robots.txt"] = robots(base_url)
    if base_url is not None:
        files["sitemap.xml"] = sitemap(base_url, [p for p in files if p.endswith(".html")])
    return dict(sorted(files.items()))
