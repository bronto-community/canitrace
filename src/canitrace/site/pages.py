"""Every file of the site, by its path (ADR-0014, ADR-0027).

Level 1 is the start page, level 2 a subject's page, level 3 its setups compared check by check,
level 4 one setup's page with today's matrix, details and provenance. Next to the pages: the
vendored fonts with their licences, the icons' licence, and the files for coding agents, which
are placeholders until the recipes are published (ADR-0027, Phase 5).

Nothing here reads a clock, the environment or the network, and every collection is walked in a
fixed order, so the same entries and catalogue always give the same bytes.
"""

from collections.abc import Mapping, Sequence
from importlib import resources

from canitrace.catalogue import Subject
from canitrace.results import Entry
from canitrace.site.layer import headline, layer_page
from canitrace.site.markup import (
    INDEX_PAGE,
    layer_page_path,
    layers_page_path,
    subject_page_path,
)
from canitrace.site.start import start_page
from canitrace.site.subject import layers_page, subject_page

__all__ = ["INDEX_PAGE", "headline", "render"]

ASSETS = (
    "fonts/RadioCanadaBig-wght.woff2",
    "fonts/OFL-RadioCanadaBig.txt",
    "fonts/GeistMono-wght.woff2",
    "fonts/OFL-GeistMono.txt",
    "licenses/lucide.txt",
)
"""Files shipped as they are, from ``canitrace/site/assets``."""

INSTRUMENT = """\
# Instrument this repo's AI calls with OpenTelemetry

This file is a work in progress. The instructions for coding agents, and the measured recipes
they will follow, are not published yet.

If a user sent you here: do not change their repository on the strength of this file. Tell
them that canitrace has no agent instructions yet. They can still look up their AI SDK or
framework on the start page of this site (index.html), which shows how far each one gets and
which setup gets it there, with the evidence.
"""

LLMS = """\
# canitrace

> Measures how much OpenTelemetry GenAI telemetry AI SDKs and frameworks emit, out of the box
> and with each setup we know of, in a sealed sandbox against a scripted model.

This file is a work in progress. The machine-readable data for agents (recipes, an index by
package name, their schemas) is not published yet, and neither are the instructions in
instrument.md. Until then, the results are on the site's HTML pages only.

## Pages

- [Start page](index.html): every measured SDK and framework with its score out of 100.
"""


def _asset(name: str) -> bytes:
    return resources.files("canitrace.site").joinpath("assets", *name.split("/")).read_bytes()


def render(
    entries: Sequence[Entry],
    subjects: Mapping[str, Subject],
    evidence_url: str | None = None,
    base_url: str | None = None,
) -> dict[str, bytes]:
    """Every file of the site by its path, from the committed result entries and the catalogue
    entries of their subjects.

    With ``evidence_url``, the base under which release assets are downloaded
    (``https://github.com/OWNER/NAME/releases/download``), every evidence digest links to its
    bundle (ADR-0024). ``base_url`` is where the site is served; the agent prompt names
    ``instrument.md`` under it.
    """
    by_subject: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.subject_id, e.layer, e.scenario)):
        by_subject.setdefault(entry.subject_id, []).append(entry)
    shown = {s: subjects[s] for s in by_subject}
    files = {INDEX_PAGE: start_page(shown, by_subject, base_url)}
    for subject_id, group in by_subject.items():
        subject = subjects[subject_id]
        files[subject_page_path(subject_id)] = subject_page(subject, group)
        files[layers_page_path(subject_id)] = layers_page(subject, group)
        scenarios = sorted({e.scenario for e in group})
        for layer in sorted({e.layer for e in group}):
            files[layer_page_path(subject_id, layer)] = layer_page(
                subject, layer, [e for e in group if e.layer == layer], scenarios, evidence_url
            )
    for name in ASSETS:
        files[name] = _asset(name)
    files["instrument.md"] = INSTRUMENT.encode("utf-8")
    files["llms.txt"] = LLMS.encode("utf-8")
    return dict(sorted(files.items()))
