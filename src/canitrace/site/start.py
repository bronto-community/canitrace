"""Level 1 (ADR-0027): the start page. The question, the before-and-after illustration with the
prompt for a coding agent, one card per measured subject with search and a runtime filter, and
"How we measure".

The page carries the site's only two scripts (ADR-0014, amended): search and copying the prompt.
Both are progressive enhancements: without them the search box and the copy button stay hidden,
and the CSS-only filter, every card and the selectable prompt remain.
"""

# ruff: noqa: E501 (the scripts, kept as ADR-0027 shows them)

from collections.abc import Mapping, Sequence

from canitrace.catalogue import Subject
from canitrace.results import Entry
from canitrace.site.checks import semconv_text
from canitrace.site.icons import icon
from canitrace.site.markup import (
    INDEX_PAGE,
    RUNTIMES,
    esc,
    kind_label,
    legend_ring,
    meta,
    page,
    ring,
    ring_svg,
    runtime_label,
    subject_page_path,
)
from canitrace.site.score import score

SEARCH_SCRIPT = """<script>
document.documentElement.classList.add('js');
addEventListener('DOMContentLoaded',()=>{const q=document.getElementById('q'),items=[...document.querySelectorAll('.grid>li')],none=document.querySelector('.empty');
q.addEventListener('input',()=>{const t=q.value.trim().toLowerCase();let n=0;for(const li of items){const hit=!t||li.dataset.find.includes(t);li.hidden=!hit;n+=hit}none.style.display=n?'none':'block'})});
</script>
"""
COPY_SCRIPT = """<script>
addEventListener('DOMContentLoaded',()=>{const b=document.getElementById('copy'),t=document.getElementById('prompt'),s=b.querySelector('span');
if(!navigator.clipboard)return;b.hidden=false;
b.addEventListener('click',()=>navigator.clipboard.writeText(t.textContent).then(()=>{s.textContent='Copied';b.classList.add('ok');
setTimeout(()=>{s.textContent='Copy prompt';b.classList.remove('ok')},1600)}))});
</script>
"""
SCRIPTS = (SEARCH_SCRIPT, COPY_SCRIPT)
"""The only scripts on the site (ADR-0014, amended 2026-12-10)."""

PROMPT = "Instrument this repo's AI calls with OpenTelemetry by following {base}instrument.md"
"""The one-line prompt (ADR-0027); ``{base}`` is the site's base URL with a final slash, or
nothing when the build has no base URL."""
STAGGER = 12
"""Cards after this many enter together, so a long grid does not take seconds to appear."""


def prompt(base_url: str | None) -> str:
    return PROMPT.format(base=f"{base_url}/" if base_url else "")


def _signals(state: str) -> str:
    rows = (
        ("span", "Traces", "s-span"),
        ("metric", "Metrics", "s-metric"),
        ("logs", "Logs", "s-logs"),
    )
    return (
        "<ul>"
        + "".join(
            f'<li class="sig {cls}" style="--k:{k}">{icon(name)}<span>{label}</span>'
            f'<i class="wire"></i><span class="st">{state}</span></li>'
            for k, (name, label, cls) in enumerate(rows)
        )
        + "</ul>"
    )


def _app(segments: list[tuple[str, float, float]], state: str) -> str:
    mini = ring_svg(segments, 40, 14)
    return (
        f'<div class="app"><div class="head">{icon("app")}<b>Your AI app</b>'
        f'<span class="mini" aria-hidden="true">{mini}</span></div>{_signals(state)}</div>'
    )


def illustration(base_url: str | None) -> str:
    """Before and after, with the prompt between; HTML and CSS only, no image."""
    text = esc(prompt(base_url)).replace("/instrument.md", "/<wbr>instrument.md")
    return (
        '<section class="hero-band rise" style="--i:2" aria-labelledby="get-h">\n'
        f'<span class="tag accent">{icon("agent")}With your coding agent</span>\n'
        '<h2 id="get-h">One prompt to instrument your app</h2>\n'
        '<figure class="story" aria-label="Before and after: you ask your coding agent to '
        'instrument your AI app">\n'
        f'<div class="pane before">\n<span class="tag">{icon("dashed")}Out of the box</span>\n'
        f"{_app([('base', 0, 12)], 'none')}\n</div>\n"
        f'<div class="pane agent">\n<span class="tag">{icon("terminal")}You ask your agent</span>\n'
        '<div class="term"><div class="bar"><span class="dots" aria-hidden="true"><i></i><i></i>'
        "<i></i></span><span>coding agent</span></div>\n"
        '<pre class="prompt" aria-label="Prompt for your coding agent"><span class="p" '
        f'aria-hidden="true">\u203a</span><code id="prompt">{text}</code></pre>\n'
        '<div class="send"><span class="hint">Paste this into your coding agent.</span>\n'
        '<button id="copy" class="copy" type="button" hidden aria-live="polite" '
        f'title="Copy the prompt to the clipboard">{icon("copy")}{icon("check")}'
        "<span>Copy prompt</span></button></div></div>\n"
        f'<p class="via">{icon("agent")}<span>The agent reads <a href="instrument.md">'
        "instrument.md</a>, applies the measured recipe for each AI SDK in your repo and tells "
        "you what telemetry you will get.</span></p>\n</div>\n"
        f'<div class="pane after">\n<span class="tag accent">{icon("signals")}With the best '
        "setup</span>\n"
        f"{_app([('base', 0, 10.6), ('gain', 12, 80)], 'sent')}\n</div>\n"
        "</figure>\n"
        '<p class="hb-cap">You can also find your SDK below and follow its recipe yourself.</p>\n'
        "</section>\n"
    )


def _find(subject: Subject) -> str:
    """What the search box matches: name, runtime, kind, package and the catalogue title."""
    words = [
        subject.family.title,
        runtime_label(subject),
        subject.language,
        kind_label(subject),
        subject.package.name,
        subject.title,
    ]
    return " ".join(words).lower()


def card(index: int, subject: Subject, entries: Sequence[Entry]) -> str:
    return (
        f'<li class="rise" style="--i:{min(index, STAGGER)}" '
        f'data-runtime="{esc(subject.runtime_name)}" data-find="{esc(_find(subject))}">'
        f'<a class="card" href="{esc(subject_page_path(subject.id))}"><span class="what">'
        f'<span class="name">{esc(subject.family.title)}</span>{meta(subject)}</span>'
        f"{ring(score(entries))}</a></li>"
    )


def _filter(runtimes: Sequence[str]) -> tuple[str, str]:
    """The runtime chips and the CSS that hides the other runtimes' cards."""
    chips = ['<input type="radio" name="l" id="l-all" checked><label for="l-all">All</label>']
    rules: list[str] = []
    for runtime in runtimes:
        label, glyph = RUNTIMES.get(runtime, (runtime, ""))
        chips.append(
            f'<input type="radio" name="l" id="l-{esc(runtime)}"><label for="l-{esc(runtime)}">'
            f"{icon(glyph) if glyph else ''}{esc(label)}</label>"
        )
        rules.append(f"body:has(#l-{runtime}:checked) .grid>li:not([data-runtime={runtime}])")
    css = (",\n".join(rules) + "{display:none}\n") if rules else ""
    return "\n".join(chips), css


HOW = (
    (
        "app",
        "Your SDK",
        "We run it as installed, in an app that starts the OpenTelemetry SDK, "
        "then again with each setup we know of.",
    ),
    (
        "sandbox",
        "Sealed sandbox",
        "It makes the same calls every time, to a scripted model, with no network access.",
    ),
    ("signals", "Its telemetry", "We collect the spans, metrics and logs it exports over OTLP."),
    (
        "checked",
        "Checked",
        "We check the telemetry against the GenAI semantic conventions: is "
        "each value there, and is it correct?",
    ),
)


def how() -> str:
    steps = "".join(
        f'<li><b>{icon(i)}{esc(t)}</b><span class="t">{esc(d)}</span></li>\n' for i, t, d in HOW
    )
    steps += (
        f'<li><b>{legend_ring(18, 16)}How far you get</b><span class="t">The ring shows the '
        "score out of the box and with the best setup.</span></li>\n"
    )
    return (
        '<section id="how" class="band how">\n<span class="label accent">How it works</span>\n'
        "<h2>How we measure</h2>\n"
        '<p class="measure">Every SDK and every setup goes through the same run.</p>\n'
        f'<ol class="line-steps">\n{steps}</ol>\n</section>\n'
    )


def _measured(entries: Sequence[Entry]) -> str:
    days = sorted({m["created_at"][:10] for e in entries for m in e.manifests})
    rubrics = ", ".join(sorted({e.result["inputs"]["rubric"] for e in entries}))
    semconv = semconv_text(
        (e.result["inputs"]["rubric"] for e in entries),
        (e.result["inputs"]["semconv"] for e in entries),
    )
    when = days[0] if days[0] == days[-1] else f"{days[0]} to {days[-1]}"
    return f"Measured {when} · rubric {rubrics} · GenAI semantic conventions {semconv}"


DESCRIPTION = (
    "How much OpenTelemetry GenAI telemetry AI SDKs and frameworks emit out of the box and with "
    "each setup we measured, and a prompt that has a coding agent set up the best one."
)


def start_page(
    subjects: Mapping[str, Subject],
    entries: Mapping[str, Sequence[Entry]],
    base_url: str | None = None,
) -> bytes:
    order = sorted(
        subjects.values(), key=lambda s: (s.family.title.lower(), runtime_label(s), s.id)
    )
    cards = "".join(card(n, s, entries[s.id]) for n, s in enumerate(order))
    known = list(RUNTIMES)
    runtimes = sorted(
        {s.runtime_name for s in order},
        key=lambda r: (known.index(r) if r in known else len(known), r),
    )
    chips, filter_css = _filter(runtimes)
    body = (
        '<section class="intro rise">\n'
        '<span class="label accent">OpenTelemetry for AI SDKs</span>\n'
        '<h1 class="measure">How far can you trace your AI&nbsp;SDK?</h1>\n'
        '<p class="measure">We run AI SDKs and frameworks and measure how much GenAI telemetry '
        "you can get from each.</p>\n</section>\n"
        f"{illustration(base_url)}"
        '<div class="tools">\n'
        f'<div class="search">{icon("search")}<label for="q" class="sr">Search</label>\n'
        '<input id="q" type="search" placeholder="Search SDKs, frameworks, packages" '
        'autocomplete="off"></div>\n'
        f'<fieldset class="filter"><legend>Runtime</legend>\n{chips}\n</fieldset>\n</div>\n'
        f'<div class="key" aria-hidden="true">\n{legend_ring(30, 14)}\n'
        '<span><span class="sw base"></span>out of the box</span>\n'
        '<span><span class="sw gain"></span>with the best setup we measured</span>\n'
        '<span><span class="sw track"></span>not reached</span>\n'
        "<span>The number is the best score, out of 100</span>\n</div>\n"
        f'<ul class="grid">{cards}</ul>\n'
        '<p class="empty">Nothing matches.</p>\n'
        f"{how()}"
    )
    every = [e for group in entries.values() for e in group]
    footer = (
        f"<p>{esc(_measured(every))}</p>\n"
        '<p>For agents: <a href="llms.txt">llms.txt</a> · <a href="instrument.md">'
        "instrument.md</a></p>\n"
    )
    return page(
        "canitrace: how far can you trace your AI SDK?",
        "",
        body,
        footer,
        head="".join(SCRIPTS),
        css=filter_css,
        description=DESCRIPTION,
        path=INDEX_PAGE,
        base_url=base_url,
    )
