"""Levels 2 and 3 (ADR-0027): a subject's page, which leads with how far it gets and which setup
gets it there, and its page comparing every setup check by check."""

import json
from collections.abc import Sequence
from typing import Any

from canitrace.catalogue import Subject
from canitrace.results import Entry
from canitrace.site.agents import subject_path
from canitrace.site.checks import (
    AREA_TITLES,
    Summed,
    area,
    area_icon,
    check_order,
    gap_note,
    semconv_text,
    summed,
    titles,
)
from canitrace.site.checks import no_telemetry as _no_telemetry
from canitrace.site.fresh import STALE_DAYS, is_stale
from canitrace.site.icons import icon
from canitrace.site.layer import package_html
from canitrace.site.markup import (
    INDEX_PAGE,
    LAYERS_PAGE,
    code,
    esc,
    facts,
    layers_page_path,
    meta,
    page,
    plural,
    ring,
    subject_name,
    subject_page_path,
)
from canitrace.site.score import Score, in_process, percent, score
from canitrace.site.setups import setup
from canitrace.site.steps import steps
from canitrace.site.verdict import LAYER_PREFERENCE, Standing, Verdict, standing, verdict

Doc = dict[str, Any]
Scenario = tuple[str, int]
METHOD = "verdict-method"
SYMBOLS = {"all": "✓", "some": "◐", "none": "○"}


def _by_layer(entries: Sequence[Entry]) -> dict[str, list[Entry]]:
    found: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.layer, e.scenario)):
        found.setdefault(entry.layer, []).append(entry)
    return found


def _scenarios(entries: Sequence[Entry]) -> list[Scenario]:
    return sorted({e.scenario for e in entries})


def _ranked(entries: Sequence[Entry]) -> tuple[list[Standing], list[str]]:
    """Compared layers best first, as the verdict ranks them, and the layers not compared."""
    scenarios = _scenarios(entries)
    compared: list[Standing] = []
    others: list[str] = []
    for layer, group in _by_layer(entries).items():
        if sorted(e.scenario for e in group) == scenarios:
            compared.append(standing(layer, group))
        else:
            others.append(layer)
    return sorted(compared, key=Standing.key), sorted(others, key=lambda x: x)


def _counts(found: Standing) -> str:
    return f"{found.capability} of {found.capability_of} checks"


def in_sentence(title: str) -> str:
    """The title inside a sentence: its first letter lower-case, unless the first word is a name
    with capitals inside it, as OpenTelemetry is."""
    word = title.split(" ", 1)[0]
    if any(c.isupper() for c in word[1:]):
        return title
    return title[:1].lower() + title[1:]


# --- what you get ---------------------------------------------------------------------------


def gets(entries: Sequence[Entry], scenarios: Sequence[Scenario]) -> tuple[str, str]:
    """What a setup gives, grouped by area: checks that pass in every scenario they apply to,
    and gaps with what was observed. Returns the heading and the grid."""
    checks = summed(entries)
    groups: dict[str, list[Summed]] = {}
    for found in checks:
        groups.setdefault(area(found.check), []).append(found)
    blocks: list[str] = []
    for prefix, found in sorted(groups.items(), key=lambda item: check_order(item[0] + ".")):
        items = [f"<li>{esc(c.title)}</li>" for c in found if c.everywhere]
        items += [
            f'<li class="gap">{esc(c.title)}<small>{esc(gap_note(c, scenarios))}</small></li>'
            for c in found
            if not c.everywhere
        ]
        blocks.append(
            f'<div><span class="label">{icon(*area_icon(prefix))}'
            f"{esc(AREA_TITLES.get(prefix, prefix))}</span><ul>{''.join(items)}</ul></div>"
        )
    every = sum(c.everywhere for c in checks)
    heading = f"{every} of {plural(len(checks), 'check')} in every scenario"
    return heading, f'<div class="gets">{"".join(blocks)}</div>\n'


def _content_line(entries: Sequence[Entry]) -> str:
    rubrics = sorted({e.result["inputs"]["rubric"] for e in entries})
    return (
        f'<p class="small muted content">{icon("content", "ic-content")}<span>Message content: '
        f"rubric {esc(', '.join(rubrics))} does not score it.</span></p>\n"
    )


# --- the setup that wins --------------------------------------------------------------------


def _decided(found: Verdict) -> str:
    other = setup(found.runner_up.layer).name if found.runner_up else ""
    return {
        "only": "It is the only setup measured on every scenario.",
        "capability": "It passes the most checks.",
        "conformance": (
            f"It passes as many checks as {other}, and more of them under the semantic "
            "conventions' names."
        ),
        "preference": (
            f"It ties with {other} on every count; a tie goes by a fixed order of setups."
        ),
    }[found.decided_by]


def _config(entries: Sequence[Entry]) -> str:
    config = entries[0].manifests[0]["layer"]["config"]
    if not config:
        return "nothing"
    return "<br>".join(code(f"{k}={json.dumps(v)}") for k, v in sorted(config.items()))


def _sidecar(entries: Sequence[Entry]) -> str:
    images = sorted(
        {
            m["layer"]["sidecar"]["image"]
            for e in entries
            for m in e.manifests
            if "sidecar" in m["layer"]
        }
    )
    image = "".join(f"<br>{code(i, 'digest')}" for i in images)
    return (
        '<p class="note"><b>Linux only, privileged.</b> It runs in a container next to your '
        "application that shares its PID namespace and reads its calls with eBPF. You change "
        f"the deployment; your code stays as it is. Image:{image}</p>\n"
    )


def _facts(found: Verdict, group: Sequence[Entry]) -> str:
    """What the setup adds and its configuration, for results that recorded no setup and so
    have no recipe (measured before ADR-0029)."""
    if found.native:
        adds = "nothing: the telemetry is built into " + ", ".join(
            package_html(p) for p in found.packages
        )
    else:
        adds = ", ".join(package_html(p) for p in found.packages)
    pre = ""
    if found.is_pre_release:
        named = [package_html(p) for p in found.pre_release]
        named += [f"{code(api)} (in {esc(s)})" for s, api in found.beta]
        pre = (
            '<p class="note"><b>Pre-release.</b> '
            + ", ".join(named)
            + ". Expect changes between releases.</p>\n"
        )
    rows = [
        (f"{icon('install')} Adds", adds),
        (f"{icon('configure')} Configuration", _config(group)),
    ]
    return (
        '<dl class="facts">'
        + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows)
        + "</dl>\n"
        + pre
        + (_sidecar(group) if setup(found.winner.layer).outside else "")
    )


def winner_panel(
    subject: Subject, found: Verdict, entries: Sequence[Entry], made: Doc | None = None
) -> str:
    """The winning setup: its recipe as steps when there is one, else what it adds."""
    winner = found.winner
    name = setup(winner.layer).name
    group = [e for e in entries if e.layer == winner.layer]
    where = "runs next to your app" if setup(winner.layer).outside else "in your process"
    chips = [_counts(winner), where] + (["pre-release"] if found.is_pre_release else [])
    runner = ""
    if found.runner_up:
        runner_up = found.runner_up
        runner = (
            f" Next: {esc(setup(runner_up.layer).name)}, {esc(_counts(runner_up))} "
            f"({percent(runner_up.capability, runner_up.capability_of)})."
        )
    return (
        f'<div class="panel"><div class="panel-head"><h3>{esc(name)}</h3>\n'
        + "".join(f'<span class="chip">{esc(c)}</span>\n' for c in chips)
        + "</div>\n"
        + (steps(made, subject.runtime_name) if made else _facts(found, group))
        + f'<p class="small muted">{esc(_decided(found))}{runner} Telemetry only: this says '
        "nothing about overhead, maintenance or combining setups. "
        f'<a href="{LAYERS_PAGE}#{METHOD}">How the best setup is chosen</a>.</p>\n'
        f'<ul class="links"><li><a href="{esc(winner.layer)}.html">{icon("checked")}'
        f"Exactly what ran, check by check</a></li></ul>\n"
        "</div>\n"
    )


# --- comparing setups -----------------------------------------------------------------------


def options(entries: Sequence[Entry]) -> str:
    """Every compared setup with its score as a bar and why it is not the best."""
    ranked, others = _ranked(entries)
    by_layer = _by_layer(entries)
    if not ranked:
        return "<p>No setup is measured on every scenario.</p>\n"
    best = ranked[0]
    has_winner = best.capability > 0
    best_checks = {c.check: c.passed for c in summed(by_layer[best.layer])}
    names = titles(entries)
    items: list[str] = []
    for found in ranked:
        value = percent(found.capability, found.capability_of)
        mine = {c.check: c.passed for c in summed(by_layer[found.layer])}
        if not has_winner:
            why = "Passes no check."
        elif found is best:
            why = "The best setup."
        elif found.capability == 0:
            why = (
                "No GenAI telemetry at all."
                if _no_telemetry(by_layer[found.layer])
                else "Passes no check."
            )
        elif (found.capability, found.conformance) == (best.capability, best.conformance):
            why = (
                "Same score. A tie goes by a fixed order: built in, the vendor's, "
                "OpenTelemetry's, the zero-code bundle, then eBPF."
            )
            if setup(found.layer).outside and not setup(best.layer).outside:
                why = "Same score. On a tie we prefer the setup that runs in your process."
        else:
            missed = sorted(
                (c for c, n in best_checks.items() if mine.get(c, 0) < n), key=check_order
            )
            extra = sorted(
                (c for c, n in mine.items() if n > best_checks.get(c, 0)), key=check_order
            )
            if missed:
                why = (
                    f"Misses {plural(len(missed), 'check')} that the best setup passes: "
                    + ", ".join(in_sentence(names.get(c, c)) for c in missed)
                    + "."
                )
            else:
                why = (
                    f"Passes the same checks, {best.conformance - found.conformance} fewer of "
                    "them under the semantic conventions' names."
                )
            if extra:
                why += (
                    f" Passes {len(extra)} the best setup misses: "
                    + ", ".join(in_sentence(names.get(c, c)) for c in extra)
                    + "."
                )
        cls = "win" if has_winner and found is best else ""
        items.append(
            f'<li class="{cls}"><span class="n"><a href="{esc(found.layer)}.html">'
            f"{esc(setup(found.layer).name)}</a><small>{esc(found.layer)} · "
            f"{found.capability}/{found.capability_of} · conformance "
            f"{found.conformance}/{found.conformance_of}</small></span>"
            f'<span class="bar"><span class="b"><span style="width:{value}%"></span></span>'
            f'<span class="v">{value}</span></span><span class="why">{esc(why)}</span></li>'
        )
    out = f'<ul class="opts">{"".join(items)}</ul>\n'
    if others:
        links = ", ".join(f'<a href="{esc(layer)}.html">{esc(layer)}</a>' for layer in others)
        out += (
            f'<p class="small muted">Not compared, because not measured on every scenario: '
            f"{links}.</p>\n"
        )
    return out


def compare_table(entries: Sequence[Entry]) -> str:
    """Checks (rows, by area) by setups (columns), passing scenarios summed per cell."""
    ranked, others = _ranked(entries)
    by_layer = _by_layer(entries)
    layers = [s.layer for s in ranked] + others
    per_layer = {layer: {c.check: c for c in summed(by_layer[layer])} for layer in layers}
    names = titles(entries)
    checks = sorted(
        {c["id"] for e in entries for c in e.result["checks"]},
        key=check_order,
    )
    head = "".join(
        f'<th scope="col"><a href="{esc(layer)}.html">{esc(layer)}</a></th>' for layer in layers
    )
    rows: list[str] = []
    current = ""
    for check in checks:
        if area(check) != current:
            current = area(check)
            rows.append(
                f'<tr><th scope="rowgroup" colspan="{len(layers) + 1}">'
                f"{esc(AREA_TITLES.get(current, current))}</th></tr>"
            )
        cells: list[str] = []
        for layer in layers:
            found = per_layer[layer].get(check)
            ran = any(check in {c["id"] for c in e.result["checks"]} for e in by_layer[layer])
            if found is None:
                word = "not applicable" if ran else "not run"
                mark = "\u2013" if ran else "—"
                cells.append(
                    f'<td class="na"><span aria-hidden="true">{mark}</span>'
                    f'<span class="sr">{word}</span></td>'
                )
                continue
            share = "all" if found.passed == found.scored else "some" if found.passed else "none"
            cls = "y" if found.passed else "n"
            cells.append(
                f'<td class="{cls}" title="passes in {share} of the scenarios it applies to">'
                f'<span aria-hidden="true">{SYMBOLS[share]}</span>'
                f'<span class="sr">{share}</span> {found.passed}/{found.scored}</td>'
            )
        rows.append(f'<tr><th scope="row">{esc(names.get(check, check))}</th>{"".join(cells)}</tr>')
    return (
        '<div class="scroll" tabindex="0" role="region" aria-labelledby="compare-caption">'
        '<table class="m"><caption id="compare-caption" class="sr">Checks by setup: scenarios '
        "passing out of those the check applies to</caption>"
        f'<thead><tr><th scope="col">Check</th>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>\n"
    )


KEY = (
    '<ul class="keyline"><li>✓ passes in every scenario it applies to</li>'
    "<li>◐ in some</li><li>○ in none</li><li>\u2013 not applicable</li>"
    "<li>— not run</li></ul>\n"
)


def verdict_method() -> str:
    order = "; ".join(f"{setup(layer).name} ({layer})" for layer in LAYER_PREFERENCE)
    return (
        f'<section class="block" aria-labelledby="{METHOD}">\n'
        f'<h2 id="{METHOD}">How the best setup is chosen</h2>\n<div class="prose">\n'
        "<ol>\n"
        "<li>Only setups measured on every scenario of the subject are compared, so a setup "
        "cannot win by having fewer scenarios measured.</li>\n"
        "<li>The setup with the most capability passes, summed over those scenarios, wins. "
        "Fail, missing, flaky and error do not count.</li>\n"
        "<li>A tie goes to the setup with more conformance passes: the same values under the "
        "semantic conventions' names and types.</li>\n"
        f"<li>A tie on both goes to the earlier setup in this order: {esc(order)}.</li>\n"
        "</ol>\n"
        "<p>The score is the share of capability checks that pass, out of 100. Out of the box "
        "is the SDK as installed, in an application that runs the OpenTelemetry SDK with OTLP "
        "export and nothing added for this SDK. The best setup is flagged as a pre-release when "
        "a package it adds (for built-in telemetry, the SDK itself) has a pre-release version, "
        "such as 1.3b0 or 2.0rc1, or when a scenario runs an API the SDK marks beta, such as a "
        "tool runner under client.beta. All of this covers telemetry only: not overhead, not "
        "maintenance, not setups used together. It is computed from the committed results when "
        "the page is built.</p>\n</div>\n</section>\n"
    )


# --- where the numbers come from ------------------------------------------------------------


def _measured(entries: Sequence[Entry]) -> str:
    days = sorted({m["created_at"][:10] for e in entries for m in e.manifests})
    return days[0] if days[0] == days[-1] else f"{days[0]} to {days[-1]}"


def _skipped(subject: Subject | None) -> list[tuple[str, str]]:
    """Scenarios the subject does not run, with the reviewed reason (ADR-0033): not measured."""
    if subject is None or not subject.skipped:
        return []
    return [
        (
            "Not measured",
            "<br>".join(f"{code(s)}: {esc(r)}" for s, r in sorted(subject.skipped.items())),
        )
    ]


def sources(entries: Sequence[Entry], subject: Subject | None = None) -> str:
    scenarios = _scenarios(entries)
    runs = sorted({len(e.manifests) for e in entries})
    run_text = (
        f"{plural(runs[0], 'run')} each" if len(runs) == 1 else f"{runs[0]} to {runs[-1]} runs each"
    )
    inputs = [e.result["inputs"] for e in entries]
    rubrics = ", ".join(sorted({i["rubric"] for i in inputs}))
    semconv = semconv_text((i["rubric"] for i in inputs), (i["semconv"] for i in inputs))
    setups = " · ".join(
        f'<a href="{esc(layer)}.html">{esc(layer)}</a>' for layer in sorted(_by_layer(entries))
    )
    return facts(
        [
            ("Measured", esc(_measured(entries))),
            (
                "Scenarios",
                esc(", ".join(f"{s[0]}/{s[1]}" for s in scenarios) + f", {run_text}"),
            ),
            *_skipped(subject),
            ("Rubric", esc(f"version {rubrics}, GenAI semantic conventions {semconv}")),
            ("Setups", setups),
            (
                "Proof",
                "Each setup's page lists every check per scenario, the expected and observed "
                "values, the packages, the configuration, and the result and evidence digests.",
            ),
        ]
    )


# --- the pages ------------------------------------------------------------------------------


def _without_sidecar(subject: Subject, entries: Sequence[Entry], made: Doc | None) -> str:
    inside = in_process(entries)
    scenarios = _scenarios(entries)
    if inside is None:
        return (
            "<details><summary>Without a sidecar: nothing</summary><div>\n"
            '<p class="muted">Inside your process, no setup we measured passes a check.</p>'
            "</div></details>\n"
        )
    best = inside.winner
    value = percent(best.capability, best.capability_of)
    heading, grid = gets([e for e in entries if e.layer == best.layer], scenarios)
    del heading
    how = ""
    if made is not None:
        how = '<h3 style="margin-top:1.2rem">How to set it up</h3>\n' + steps(
            made, subject.runtime_name
        )
    return (
        f"<details><summary>Without a sidecar: {esc(in_sentence(setup(best.layer).name))}, "
        f"{value}</summary><div>\n"
        "<p class=\"muted\">If you can't run privileged containers, or don't run Linux, the best "
        f"you get inside your process is {value} ({esc(_counts(best))}), with "
        f'<a href="{esc(best.layer)}.html">{esc(in_sentence(setup(best.layer).name))}</a>.</p>\n'
        f"{how}"
        '<h3 style="margin-top:1.2rem">What you get that way</h3>'
        f"{grid}</div></details>\n"
    )


def freshness(recipe: Doc, as_of: str) -> tuple[str, str]:
    """The hero's line with the measured dates and until when they count as current, and, when
    the measurement is stale on ``as_of``, the note that says so (ADR-0035)."""
    measured, until = recipe["measured"], recipe["stale_after"]
    days = measured["from"]
    if measured["to"] != days:
        days = f"{days} to {measured['to']}"
    line = f'<span class="small muted">Measured {esc(days)} · current until {esc(until)}</span>'
    if not is_stale(measured["from"], as_of):
        return line, ""
    note = (
        f'<p class="note" role="note"><b>Stale.</b> Measured {esc(days)}: more than '
        f"{STALE_DAYS} days ago, so these results counted as current until {esc(until)}. The "
        "SDK and its instrumentation may have changed since; take the numbers as a guide until "
        "it is measured again.</p>\n"
    )
    return line, note


def subject_page(
    subject: Subject,
    entries: Sequence[Entry],
    recipe: Doc,
    as_of: str,
    base_url: str | None = None,
) -> bytes:
    """The subject's page; ``recipe`` is its ``canitrace.recipe/1`` document, which the site
    also publishes under ``api/v1/``. ``as_of`` is the date it is marked stale against."""
    found = verdict(entries, subject.beta)
    made = {r["role"]: r for r in recipe["recipes"]}
    scored: Score = score(entries, found)
    scenarios = _scenarios(entries)
    package = subject.package
    dates, stale = freshness(recipe, as_of)
    hero = (
        '<p class="crumbs"><a href="../../index.html">All SDKs</a></p>\n'
        '<section class="hero rise">\n<div>\n'
        f"{meta(subject)}\n<h1>{esc(subject.family.title)}</h1>\n"
        f'<span class="pkg">{esc(package.name)} {esc(package.version)}</span><br>\n'
        f"{dates}<br>\n"
        '<a class="go" href="#there">How to get there <span aria-hidden="true">↓</span></a>\n'
        f"</div>\n{ring(scored, 220, 8)}\n</section>\n"
    )
    there = (
        '<section class="block" id="there">\n<h2>How to get there</h2>\n'
        f"{stale}"
        f'<p class="lead">{scored.lead()}</p>\n'
        + (winner_panel(subject, found, entries, made.get("recommended")) if found else "")
        + "</section>\n"
    )
    what = ""
    if found:
        heading, grid = gets([e for e in entries if e.layer == found.winner.layer], scenarios)
        what = (
            '<section class="block">\n<span class="label accent">What you get</span>\n'
            f'<h2 style="margin-top:.6rem">{esc(heading)}</h2>\n{grid}'
            f"{_content_line(entries)}</section>\n"
        )
    details = [
        '<section class="block" style="padding-bottom:0">\n'
        '<span class="label accent">Details</span>\n<div style="margin-top:1rem">\n'
    ]
    if found and setup(found.winner.layer).outside:
        details.append(_without_sidecar(subject, entries, made.get("in_process")))
    details.append(
        f"<details><summary>Every setup we measured</summary><div>\n{options(entries)}"
        f'<p class="small"><a href="{LAYERS_PAGE}#{METHOD}">How the best setup is chosen</a>'
        "</p></div></details>\n"
        "<details><summary>Check by check</summary><div>\n"
        f"{KEY}{compare_table(entries)}"
        f'<p class="small">Each column links to that setup\'s page, with every scenario, the '
        f'expected and observed values and the evidence. <a href="{LAYERS_PAGE}">All setups on '
        "one page</a>.</p></div></details>\n"
        "<details><summary>Where the numbers come from</summary><div>\n"
        f"{sources(entries, subject)}</div></details>\n</div>\n</section>\n"
    )
    footer = (
        '<p><a href="../../index.html">All SDKs</a> · For agents: <a href="../../'
        f'{esc(subject_path(subject.id))}">this recipe as JSON</a></p>\n'
    )
    return page(
        f"{subject_name(subject)}: canitrace",
        "../../",
        hero + there + what + "".join(details),
        footer,
        description=(
            f"How much OpenTelemetry GenAI telemetry {subject_name(subject)} emits out of the "
            "box and with each setup we measured, and the setup to use."
        ),
        path=subject_page_path(subject.id),
        base_url=base_url,
    )


def layers_page(subject: Subject, entries: Sequence[Entry], base_url: str | None = None) -> bytes:
    name = subject_name(subject)
    body = (
        f'<p class="crumbs"><a href="../../{INDEX_PAGE}">All SDKs</a> / '
        f'<a href="{INDEX_PAGE}">{esc(name)}</a> / Every setup</p>\n'
        '<section class="layer-head rise">\n'
        f'<span class="label accent">{esc(name)}</span>\n'
        "<h1>Every setup, check by check</h1>\n"
        "<p>How each setup we measured does on every check of the rubric, summed over the "
        "scenarios the check applies to. Each column links to the setup's own page.</p>\n"
        "</section>\n"
        f"{KEY}{compare_table(entries)}"
        '<section class="block" style="margin-top:2rem">\n<h2>Scores</h2>\n'
        f"{options(entries)}</section>\n"
        f"{verdict_method()}"
        '<section class="block">\n<h2>Where the numbers come from</h2>\n'
        f"{sources(entries, subject)}</section>\n"
    )
    footer = (
        f'<p><a href="{INDEX_PAGE}">{esc(name)}</a> · <a href="../../{INDEX_PAGE}">All SDKs</a>'
        "</p>\n"
    )
    return page(
        f"Every setup, {name}: canitrace",
        "../../",
        body,
        footer,
        description=(
            f"Every setup of {name} that we measured, compared check by check against "
            "the OpenTelemetry GenAI rubric."
        ),
        path=layers_page_path(subject.id),
        base_url=base_url,
    )
