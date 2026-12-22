"""What every page of the site is built from: escaping, the page shell, the ring and labels.

Every value that reaches a page goes through ``esc`` (``html.escape`` with quotes), whatever its
source: notes in a result describe untrusted telemetry (ADR-0006), and the rest is escaped too so
that no caller has to decide what is safe.
"""

import html
from collections.abc import Iterable

from canitrace.catalogue import Subject
from canitrace.site.icons import icon
from canitrace.site.score import Score
from canitrace.site.style import style

INDEX_PAGE = "index.html"
SUBJECT_DIR = "subjects"
LAYERS_PAGE = "layers.html"

RUNTIMES = {
    "python": ("Python", "python"),
    "node": ("Node.js", "node"),
    "java": ("Java", "java"),
}
"""A runtime's label and icon."""
KINDS = {"sdk": ("Provider SDK", "sdk"), "framework": ("Framework", "framework")}
"""A family kind's label and icon."""


def esc(value: object) -> str:
    """Text for an HTML element or a quoted attribute. Every rendered value passes here."""
    return html.escape(str(value), quote=True)


def runtime_label(subject: Subject) -> str:
    return RUNTIMES.get(subject.runtime_name, (subject.runtime_name, ""))[0]


def kind_label(subject: Subject) -> str:
    return KINDS[subject.family.kind][0]


def subject_name(subject: Subject) -> str:
    """The family's title and the runtime, as a page title or a crumb: "Anthropic SDK (Node.js)"."""
    return f"{subject.family.title} ({runtime_label(subject)})"


def meta(subject: Subject) -> str:
    """The runtime and the kind, each as a label with its icon."""
    runtime, runtime_icon = RUNTIMES.get(subject.runtime_name, (subject.runtime_name, ""))
    kind, kind_icon = KINDS[subject.family.kind]
    parts = [
        f'<span class="label">{icon(runtime_icon) if runtime_icon else ""}{esc(runtime)}</span>',
        f'<span class="label">{icon(kind_icon)}{esc(kind)}</span>',
    ]
    return f'<span class="meta">{"".join(parts)}</span>'


def subject_dir(subject_id: str) -> str:
    return f"{SUBJECT_DIR}/{subject_id}"


def subject_page_path(subject_id: str) -> str:
    return f"{subject_dir(subject_id)}/{INDEX_PAGE}"


def layers_page_path(subject_id: str) -> str:
    return f"{subject_dir(subject_id)}/{LAYERS_PAGE}"


def layer_page_path(subject_id: str, layer: str) -> str:
    return f"{subject_dir(subject_id)}/{layer}.html"


def _number(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _arc(cls: str, start: float, length: float, width: int) -> str:
    offset = f' stroke-dashoffset="-{_number(start)}"' if start else ""
    return (
        f'<circle class="{cls}" cx="50" cy="50" r="42" fill="none" stroke-width="{width}" '
        f'pathLength="100" stroke-dasharray="{_number(length)} {_number(100 - length)}"'
        f'{offset} transform="rotate(-90 50 50)"/>'
    )


def ring_svg(
    segments: Iterable[tuple[str, float, float]],
    size: int,
    width: int,
    label: str = "",
    number: int | None = None,
    dashed: bool = False,
) -> str:
    """A score ring: a faint track, then the arcs, and the number in the centre if there is one.
    With an empty ``label`` the ring is decoration."""
    track = "track dashed" if dashed else "track"
    arcs = "".join(_arc(cls, start, length, width) for cls, start, length in segments)
    text = ""
    if number is not None:
        font = 29 if number >= 100 else 34
        text = (
            f'<text x="50" y="51" text-anchor="middle" dominant-baseline="central" '
            f'font-size="{font}">{number}</text>'
        )
    return (
        f'<svg class="donut" width="{size}" height="{size}" viewBox="0 0 100 100" role="img" '
        f'aria-label="{esc(label)}"><title>{esc(label)}</title>'
        f'<circle class="{track}" cx="50" cy="50" r="42" fill="none" stroke-width="{width}"/>'
        f"{arcs}{text}</svg>"
    )


def ring(found: Score, size: int = 82, width: int = 9) -> str:
    """The subject's score ring, its counts in the title (ADR-0027, section 2)."""
    return ring_svg(
        found.segments(),
        size,
        width,
        found.title(),
        found.best_percent,
        dashed=found.best is not None and found.out_of_the_box is None,
    )


def legend_ring(size: int, width: int) -> str:
    """The ring the legend and "How we measure" explain it with: a made-up 45 and 85."""
    return ring_svg([("base", 0, 43.6), ("gain", 45, 40)], size, width)


def facts(pairs: Iterable[tuple[str, str]], cls: str = "facts") -> str:
    """A definition list; values are HTML already built from escaped parts."""
    rows = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in pairs)
    return f'<dl class="{cls}">{rows}</dl>\n'


def code(value: object, cls: str = "") -> str:
    attribute = f' class="{esc(cls)}"' if cls else ""
    return f"<code{attribute}>{esc(value)}</code>"


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


FONT_NOTE = (
    'Fonts: <a href="{root}fonts/OFL-RadioCanadaBig.txt">Radio Canada Big</a> and '
    '<a href="{root}fonts/OFL-GeistMono.txt">Geist Mono</a>, under the SIL Open Font License. '
    'Icons: <a href="{root}licenses/lucide.txt">Lucide</a>, under the ISC licence.'
)


def site_url(base_url: str, path: str) -> str:
    """The public address of a page: ``index.html`` is served at its directory."""
    if path == INDEX_PAGE:
        return f"{base_url}/"
    if path.endswith(f"/{INDEX_PAGE}"):
        path = path[: -len(INDEX_PAGE)]
    return f"{base_url}/{path}"


PREVIEW_IMAGE = "og.png"
FAVICON = "favicon.svg"


def discovery(
    title: str,
    root: str,
    description: str,
    path: str,
    base_url: str | None,
    noindex: bool,
) -> str:
    """The head tags that say what a page is: description, canonical link, favicon, and the
    Open Graph and Twitter card tags for a link preview."""
    lines = [f'<link rel="icon" href="{root}{FAVICON}" type="image/svg+xml">']
    if noindex:
        lines.append('<meta name="robots" content="noindex">')
    if description:
        lines.append(f'<meta name="description" content="{esc(description)}">')
    og = [("og:type", "website"), ("og:site_name", "canitrace"), ("og:title", title)]
    if description:
        og.append(("og:description", description))
    if base_url is not None and path:
        address = site_url(base_url, path)
        lines.append(f'<link rel="canonical" href="{esc(address)}">')
        og.append(("og:url", address))
    if base_url is not None:
        og.append(("og:image", f"{base_url}/{PREVIEW_IMAGE}"))
        og.append(("og:image:width", "1200"))
        og.append(("og:image:height", "630"))
        og.append(("og:image:alt", "canitrace"))
    lines += [f'<meta property="{k}" content="{esc(v)}">' for k, v in og]
    card = "summary_large_image" if base_url is not None else "summary"
    lines.append(f'<meta name="twitter:card" content="{card}">')
    return "\n".join(lines) + "\n"


def page(
    title: str,
    root: str,
    body: str,
    footer: str = "",
    *,
    head: str = "",
    css: str = "",
    description: str = "",
    path: str = "",
    base_url: str | None = None,
    noindex: bool = False,
) -> bytes:
    """A complete page. ``root`` leads back to the site root ("" or "../../"); ``head`` holds
    the start page's two scripts and nothing else; ``footer`` comes before the common lines.
    ``description`` and ``path`` (the page's own path in the site) feed the description, the
    canonical link and the preview tags; with ``base_url`` those that need an absolute address
    (canonical, ``og:url``, the preview image) are written too, without it they are left out."""
    nav = (
        f'<header class="top"><a class="brand" href="{root}{INDEX_PAGE}">canitrace</a>\n'
        f'<nav aria-label="Site"><a href="{root}{INDEX_PAGE}#how">How it works</a>'
        f'<a href="{root}llms.txt">For agents</a></nav></header>\n'
    )
    common = (
        '<footer class="foot">\n'
        "<p><strong>Pre-alpha.</strong> These results come from a harness that is still being "
        "built. Nothing here should be cited.</p>\n"
        f"{footer}"
        f"<p>{FONT_NOTE.format(root=root)}</p>\n</footer>\n"
    )
    text = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n"
        f"{discovery(title, root, description, path, base_url, noindex)}"
        f"<style>\n{style(root, css)}</style>\n{head}</head>\n"
        f'<body>\n<div class="wrap">\n{nav}\n<main>\n{body}</main>\n{common}\n</div>\n'
        "</body>\n</html>\n"
    )
    return text.encode("utf-8")
