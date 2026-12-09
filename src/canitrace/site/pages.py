"""HTML pages of the site, built as plain strings (ADR-0014).

Every value that reaches the page goes through ``esc`` (``html.escape`` with quotes), whatever
its source: notes in a result describe untrusted telemetry (ADR-0006), and the rest is escaped
too so that no caller has to decide what is safe. Nothing here reads a clock, the environment or
the network, and every collection is walked in a fixed order, so the same entries always give
the same bytes.
"""

import html
import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any, cast

from canitrace.evidence import bundle_name, release_tag
from canitrace.results import Entry
from canitrace.rubric import (
    DEFAULT_API,
    load_rubric,
    load_scenario,
    manifest_api,
    truth_keys,
    unreported_keys,
)
from canitrace.site.verdict import LAYER_PREFERENCE, Standing, Verdict, passes, verdict

Doc = dict[str, Any]
Scenario = tuple[str, int]

INDEX_PAGE = "index.html"
SUBJECT_DIR = "subjects"

# What each outcome looks like: a symbol, a word and what it means (ADR-0009). Colour is a third
# cue, never the only one.
OUTCOMES: dict[str, tuple[str, str, str]] = {
    "pass": ("✓", "pass", "Present and correct."),
    "fail": ("✗", "fail", "Present but wrong: the value, type or placement."),
    "missing": ("○", "missing", "Expected and not emitted."),
    "not_applicable": (
        "\u2013",
        "n/a",
        "Declared not applicable to the subject in its reviewed catalogue entry; never inferred.",
    ),
    "error": ("!", "error", "The scorer could not evaluate the check, e.g. unreadable evidence."),
    "flaky": ("≈", "flaky", "The repeats disagree; the detail lists the outcome of each repeat."),
}
NO_CONFORMANCE = ("·", "no spec", "The check has no spec backing, so it has no conformance axis.")
AXES = {
    "capability": (
        "cap",
        "Capability: the information is there and correct, under any known name.",
    ),
    "conformance": (
        "conf",
        "Conformance: it is there under the semantic-convention name and type, on a GenAI span.",
    ),
}
AREAS = (("call", "Call"), ("usage", "Usage"), ("span", "Span"), ("metric", "Metric"))
AREA_TITLES = dict((*AREAS, ("error", "Error")))
LAYERS = {
    "L0": "Native, default settings",
    "L1": "Native, all telemetry options on",
    "L2": "Instrumentation from the subject's vendor",
    "L3": "OpenTelemetry project instrumentation",
    "L3-auto": "OpenTelemetry zero-code bundle (opentelemetry-bootstrap), as shipped",
    "OBI": "OpenTelemetry eBPF Instrumentation (OBI), outside the process",
}
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

SCORE_STEPS = 10


def score_class(passed: int, total: int) -> str:
    """CSS class for a score: red at 0, green at all, graded between; neutral without a total."""
    if total <= 0:
        return "sc-none"
    if passed <= 0:
        return "sc-0"
    if passed >= total:
        return f"sc-{SCORE_STEPS}"
    return f"sc-{min(SCORE_STEPS - 1, max(1, round(passed / total * SCORE_STEPS)))}"


def _score_css() -> str:
    # Hue runs red (0) to green (120) through amber; dark text on a light tint keeps AA contrast.
    rules = [".sc{display:inline-block;padding:0 .35rem;border-radius:.25rem;font-weight:600}"]
    rules.append(".sc-none{background:#eee;color:#333}")
    for step in range(SCORE_STEPS + 1):
        hue = round(120 * step / SCORE_STEPS)
        rules.append(
            f".sc-{step}{{background:hsl({hue} 70% 86%);color:hsl({hue} 80% 14%);"
            f"box-shadow:inset 0 0 0 1px hsl({hue} 45% 55%)}}"
        )
    return "\n".join(rules)


def score(passed: int, total: int, axis: str = "") -> str:
    """A pass count as text, tinted by ratio, with the plain reading as its title."""
    noun = f"{axis} checks" if axis else "checks"
    return (
        f'<span class="sc {score_class(passed, total)}" title="{passed} of {total} {noun} pass">'
        f"{passed}/{total}</span>"
    )


STYLE = (
    """
:root{--fg:#1b1b1b;--muted:#4a4a4a;--line:#c4c4c4;--head:#f0f0f0;--link:#0b5394}
*{box-sizing:border-box}
body{margin:0;font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--fg);
background:#fff}
header,main,footer{max-width:72rem;margin:0 auto;padding:0 1rem}
header{padding-top:1rem}
a{color:var(--link)}
a:focus-visible,.scroll:focus-visible{outline:3px solid var(--link);outline-offset:2px}
h1{font-size:1.75rem;margin:.5rem 0}
h2{font-size:1.35rem;margin-top:2rem}
h3{font-size:1.15rem}
h4{font-size:1rem;margin-bottom:.25rem}
code{font:.875em ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.digest{word-break:break-all}
.muted{color:var(--muted)}
.notice{border-left:4px solid #6b6b6b;background:#f4f4f4;padding:.5rem .75rem}
.scroll{overflow-x:auto;margin:.75rem 0}
table{border-collapse:collapse}
caption{text-align:left;padding:.25rem 0;color:var(--muted)}
th,td{border:1px solid var(--line);padding:.4rem .5rem;text-align:left;vertical-align:top}
thead th{background:var(--head)}
th[scope=rowgroup]{background:#f7f7f7}
th[scope=row]{font-weight:400}
.cell{display:flex;flex-direction:column;align-items:flex-start;gap:.25rem;
text-decoration:none;color:inherit}
.cell:hover .o{text-decoration:underline}
.o{display:inline-block;padding:0 .4rem;border:1px solid;border-radius:.25rem;font-size:.875rem;
white-space:nowrap}
.o abbr{text-decoration:none;font-size:.75rem;font-weight:600}
.o-pass{background:#e3f4e6;color:#0f4d1d;border-color:#6fb37f}
.o-fail{background:#fde2e2;color:#7d1010;border-color:#d98080}
.o-missing{background:#fff3cd;color:#5a4100;border-color:#c9a43c}
.o-not_applicable,.o-none{background:#eee;color:#333;border-color:#a8a8a8}
.o-error{background:#ece3fb;color:#3d1a7a;border-color:#9f80d4}
.o-flaky{background:#ffe7d1;color:#6a3100;border-color:#d9955a}
.absent{color:var(--muted)}
.note{display:block;font-size:.875rem;color:var(--muted)}
dl.facts{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:.5rem 0}
dl.facts dt{font-weight:600}
dl.facts dd{margin:0}
ul.plain{list-style:none;padding:0;margin:0}
.verdict{border:2px solid #6fb37f;background:#f3faf4;padding:.25rem 1rem;margin:1rem 0}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
section.check{border-top:1px solid var(--line);margin-top:1.5rem}
:target{scroll-margin-top:1rem}
tr:target,section:target{outline:3px solid var(--link);outline-offset:-3px}
footer{border-top:1px solid var(--line);margin-top:3rem;padding-bottom:2rem;font-size:.9rem}
details{margin:.5rem 0}
summary{cursor:pointer}
@media (max-width:40rem){dl.facts{grid-template-columns:1fr}dl.facts dd{margin-left:1rem}}
.verdict h2{color:#0f4d1d}
.win{font-weight:700;border-bottom:3px solid #2e8540}
"""
    + _score_css()
    + "\n"
)


def esc(value: object) -> str:
    """Text for an HTML element or a quoted attribute. Every rendered value passes here."""
    return html.escape(str(value), quote=True)


# --- facts derived from the documents -------------------------------------------------------


def scenario_label(scenario: Scenario) -> str:
    return f"{scenario[0]} v{scenario[1]}"


def scenario_anchor(scenario: Scenario) -> str:
    return f"{scenario[0]}.v{scenario[1]}"


def rubric_checks(entry: Entry) -> dict[str, Doc]:
    rubric = load_rubric(entry.result["inputs"]["rubric"])
    return {c["id"]: c for c in rubric["checks"]}


def truth(scenario: Scenario, api: str = DEFAULT_API) -> Doc:
    """The scenario's true values as one API serves them (ADR-0018)."""
    return cast(Doc, load_scenario(*scenario, api)["truth"])


def area(check_id: str) -> str:
    return check_id.split(".", 1)[0]


def check_order(check_id: str) -> tuple[int, str]:
    names = [a for a, _ in AREAS] + ["error"]
    prefix = area(check_id)
    return (names.index(prefix) if prefix in names else len(names), check_id)


def tally(result: Doc) -> tuple[int, int, int, int]:
    """Passes and scored checks per axis; not-applicable checks are not scored."""
    return (*passes(result, "capability"), *passes(result, "conformance"))


def headline(result: Doc) -> str:
    cap, cap_of, conf, conf_of = tally(result)
    return f"{cap}/{cap_of} capability, {conf}/{conf_of} conformance"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def what_is_checked(check: Doc) -> str:
    probe = check["probe"]
    kind = probe["type"]
    if kind == "span_attribute":
        return f"Span attribute {probe['attribute']} ({probe['value_type']}) on the call span."
    if kind == "metric":
        attributes = ", ".join(probe["required_attributes"]) or "none"
        return (
            f"Metric {probe['metric']}: a {probe['instrument']} with unit {probe['unit']}, "
            f"required attributes {attributes}."
        )
    if kind == "span_kind":
        return "Span kind of the call span."
    if kind == "span_name":
        return f"Name of the call span, in the form {probe['expect']}."
    if kind == "span_status":
        return "Status of the call span."
    if kind == "span_count":
        return "Number of call spans for each model call; catches double instrumentation."
    return f"Probe {kind}."


def expected(check: Doc, scenario: Scenario, api: str = DEFAULT_API) -> str:
    """What the scenario's truth makes the check expect."""
    probe = check["probe"]
    expect = probe["expect"]
    known = truth(scenario, api)
    kind = probe["type"]
    unreported = sorted(truth_keys(check) & unreported_keys(known))
    if unreported:
        return f"nothing: the API does not report {', '.join(unreported)}"
    if kind == "span_attribute":
        if "truth" in expect:
            key = expect["truth"]
            others = known.get("equivalents", {}).get(key, [])
            alternatives = "".join(f" or {json.dumps(v)}" for v in others)
            return f"{probe['attribute']} = {json.dumps(known[key])}{alternatives}"
        return f"{probe['attribute']} present"
    if kind == "metric":
        if "count" in expect:
            return f"{_plural(known[expect['count']], 'recording')} of {probe['metric']}"
        sums = expect["sum_by"]
        parts = [f"{sums['attribute']}={k}: {known[v]}" for k, v in sorted(sums["values"].items())]
        return f"sum of {probe['metric']} by " + ", ".join(parts)
    if kind == "span_name":
        return "name " + _PLACEHOLDER.sub(lambda m: str(known[m[1]]), expect)
    if kind == "span_kind":
        return f"kind {expect}"
    if kind == "span_status":
        return f"status {expect}"
    if kind == "span_count":
        return f"{_plural(known['calls'], 'call span')} for {_plural(known['calls'], 'call')}"
    return ""


# --- page parts ---------------------------------------------------------------------------


def page(title: str, crumbs: str, body: str, footer: str) -> bytes:
    text = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
        f'<header><nav aria-label="Breadcrumb">{crumbs}</nav></header>\n'
        f"<main>\n{body}</main>\n<footer>\n{footer}</footer>\n</body>\n</html>\n"
    )
    return text.encode("utf-8")


def notice() -> str:
    return (
        '<p class="notice"><strong>Pre-alpha.</strong> These results come from a harness that '
        "is still being built. Nothing here should be cited.</p>\n"
    )


def badge(axis: str | None, outcome: str | None) -> str:
    """An outcome as symbol and word (plus colour), labelled with its axis if one is given."""
    symbol, word, _ = OUTCOMES[outcome] if outcome else NO_CONFORMANCE
    label = ""
    if axis:
        short, meaning = AXES[axis]
        label = f'<abbr title="{esc(meaning)}">{esc(short)}</abbr> '
    return (
        f'<span class="o o-{esc(outcome or "none")}">{label}'
        f'<span aria-hidden="true">{esc(symbol)}</span> {esc(word)}</span>'
    )


def legend() -> str:
    rows = "".join(
        f"<dt>{badge(None, o)}</dt><dd>{esc(meaning)}</dd>"
        for o, (_, _, meaning) in OUTCOMES.items()
    )
    rows += f"<dt>{badge(None, None)}</dt><dd>{esc(NO_CONFORMANCE[2])}</dd>"
    rows += (
        '<dt><span class="absent"><span aria-hidden="true">—</span> not run</span></dt>'
        "<dd>The check is not part of this scenario.</dd>"
    )
    axes = "".join(
        f"<li><strong>{esc(short)}</strong>: {esc(meaning)}</li>"
        for short, meaning in AXES.values()
    )
    return (
        '<section aria-labelledby="legend">\n<h2 id="legend">How to read this</h2>\n'
        "<p>Each check is scored on two axes, shown as two badges in every cell, capability "
        "first:</p>\n"
        f"<ul>{axes}</ul>\n"
        f'<dl class="facts">{rows}</dl>\n'
        "<p>Counts such as 9/12 are passes out of the checks scored on that axis; not-applicable "
        "checks are not scored. They are computed when the page is built.</p>\n</section>\n"
    )


def _facts(pairs: Iterable[tuple[str, str]]) -> str:
    """A definition list; values are HTML already built from escaped parts."""
    return (
        '<dl class="facts">'
        + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in pairs)
        + ("</dl>\n")
    )


def _code(value: object, cls: str = "") -> str:
    attribute = f' class="{esc(cls)}"' if cls else ""
    return f"<code{attribute}>{esc(value)}</code>"


def _package(package: Doc) -> str:
    return f"{_code(package['name'])} {esc(package['version'])} ({esc(package['ecosystem'])})"


def _distinct(values: Iterable[str]) -> list[str]:
    return sorted(set(values))


def _lines(values: Sequence[str]) -> str:
    """Several distinct values, one per line; a single value as it is."""
    if len(values) == 1:
        return values[0]
    return '<ul class="plain">' + "".join(f"<li>{v}</li>" for v in values) + "</ul>"


def _across(entries: Sequence[Entry], render: Callable[[Doc], str]) -> str:
    return _lines(_distinct(render(m) for e in entries for m in e.manifests))


def _layer_packages(manifest: Doc) -> str:
    packages = manifest["layer"]["packages"]
    if not packages:
        return "none (native)"
    return "<br>".join(_package(p) for p in packages)


def _layer_config(manifest: Doc) -> str:
    config = manifest["layer"]["config"]
    if not config:
        return "none"
    return "<br>".join(_code(f"{k}={json.dumps(v)}") for k, v in sorted(config.items()))


def _runtime(manifest: Doc) -> str:
    env = manifest["environment"]
    runtime = env["runtime"]
    return esc(f"{runtime['name']} {runtime['version']} on {env['os']}/{env['arch']}")


def _harness(manifest: Doc) -> str:
    harness = manifest["harness"]
    return f"{esc(harness['version'])} at commit {_code(harness['commit'], 'digest')}"


def evidence_note(evidence_url: str | None) -> str:
    if evidence_url is None:
        return "it is not published yet."
    return (
        "each links to its bundle: the run's manifest, evidence index and every captured file "
        "(OTLP exports, mock journal, console output, lock file), as a <code>.tar.gz</code> "
        "named by that digest. <code>python -m canitrace.evidence verify</code> re-hashes a "
        "downloaded bundle; <code>python -m canitrace.evidence fetch</code> downloads, verifies "
        "and unpacks one for scoring again."
    )


def evidence_item(evidence: str, index: Doc, evidence_url: str | None) -> str:
    """One repeat's evidence digest, linked to its bundle when evidence is published."""
    code = _code(evidence, "digest")
    if evidence_url is None:
        return f"<li>{code}</li>"
    href = f"{evidence_url}/{release_tag(index)}/{bundle_name(evidence)}"
    return f'<li><a href="{esc(href)}">{code}</a></li>'


def provenance(
    entries: Sequence[Entry],
    subject_href: Callable[[str], str] | None,
    evidence_url: str | None = None,
) -> str:
    """The footer: what every result on the page was computed from and measured with."""
    inputs = [e.result["inputs"] for e in entries]
    scorers = _distinct(
        f"{esc(i['scorer']['version'])} at commit {_code(i['scorer']['commit'], 'digest')}"
        for i in inputs
    )
    out = [
        '<h2 id="provenance">Provenance</h2>\n',
        f"<p>Built from {_plural(len(entries), 'committed result')} and the packaged rubric and "
        "scenarios they name; nothing else is read. Evidence is named by its SHA-256 digest "
        f"(the digest of its evidence index); {evidence_note(evidence_url)}</p>\n",
        _facts(
            [
                ("Rubric", _lines(_distinct(esc(i["rubric"]) for i in inputs))),
                ("Semantic conventions", _lines(_distinct(esc(i["semconv"]) for i in inputs))),
                ("Scorer", _lines(scorers)),
            ]
        ),
    ]
    groups: dict[tuple[str, str], list[Entry]] = {}
    for entry in entries:
        groups.setdefault((entry.subject_id, entry.layer), []).append(entry)
    for (subject, layer), group in sorted(groups.items()):
        title = f"{subject} {layer}"
        link = (
            f' (<a href="{esc(subject_href(subject))}#{esc(layer)}">results</a>)'
            if subject_href
            else ""
        )
        out.append(
            f"<details>\n<summary>{esc(title)}: {_plural(len(group), 'scenario')}{link}</summary>\n"
        )
        out.append(
            _facts(
                [
                    (
                        "Subject package",
                        _across(group, lambda m: _package(m["subject"]["package"])),
                    ),
                    ("Layer", esc(f"{layer}, {LAYERS.get(layer, '')}")),
                    ("Layer packages", _across(group, _layer_packages)),
                    ("Layer configuration", _across(group, _layer_config)),
                    ("Runtime", _across(group, _runtime)),
                    (
                        "Image digest",
                        _across(group, lambda m: _code(m["environment"]["image_digest"], "digest")),
                    ),
                    (
                        "Lock",
                        _across(
                            group,
                            lambda m: (
                                f"{esc(m['lock']['format'])} sha256 "
                                + _code(m["lock"]["sha256"], "digest")
                            ),
                        ),
                    ),
                    ("Harness", _across(group, _harness)),
                ]
            )
        )
        for entry in group:
            times = sorted(m["created_at"] for m in entry.manifests)
            mocks = _across(
                [entry],
                lambda m: (
                    f"{esc(m['mock']['version'])}, script sha256 "
                    + _code(m["mock"]["script_sha256"], "digest")
                ),
            )
            evidence = "".join(
                evidence_item(d, index, evidence_url)
                for d, index in zip(entry.result["inputs"]["evidence"], entry.indexes, strict=True)
            )
            out.append(f"<h3>{esc(scenario_label(entry.scenario))}</h3>\n")
            out.append(
                _facts(
                    [
                        ("Repeats", esc(len(entry.manifests))),
                        ("Measured", esc(f"{times[0]} to {times[-1]}")),
                        ("Mock", mocks),
                        ("Result sha256", _code(entry.result_sha256, "digest")),
                        ("Evidence, per repeat", f"<ol>{evidence}</ol>"),
                    ]
                )
            )
        out.append("</details>\n")
    return "".join(out)


# --- the verdict (ADR-0020) ------------------------------------------------------------------

METHOD = "verdict-method"


def counts(standing: Standing) -> str:
    return (
        f"{standing.capability}/{standing.capability_of} capability, "
        f"{standing.conformance}/{standing.conformance_of} conformance"
    )


def counts_html(standing: Standing) -> str:
    return (
        f"{score(standing.capability, standing.capability_of, 'capability')} capability, "
        f"{score(standing.conformance, standing.conformance_of, 'conformance')} conformance"
    )


def headline_html(result: Doc) -> str:
    cap, cap_of, conf, conf_of = tally(result)
    return (
        f"{score(cap, cap_of, 'capability')} capability, "
        f"{score(conf, conf_of, 'conformance')} conformance"
    )


def layer_title(layer: str) -> str:
    return f"{layer}: {LAYERS[layer]}" if layer in LAYERS else layer


def _decided(found: Verdict) -> str:
    other = found.runner_up.layer if found.runner_up else ""
    return {
        "only": "The only layer compared.",
        "capability": "Decided by capability passes.",
        "conformance": f"Tied with {other} on capability passes; decided by conformance passes.",
        "preference": (
            f"Tied with {other} on capability and conformance passes; decided by layer preference."
        ),
    }[found.decided_by]


def verdict_section(found: Verdict | None) -> str:
    out = [
        '<section class="verdict" aria-labelledby="verdict">\n'
        '<h2 id="verdict">Verdict: the layer with the best telemetry</h2>\n'
    ]
    if found is None:
        out.append(
            "<p>No verdict: no layer is measured on every scenario, or none passes a single "
            "capability check.</p>\n"
        )
    else:
        winner = found.winner
        packages = ", ".join(_package(p) for p in found.packages)
        adds = "built into" if found.native else "adds"
        facts = [(f"{winner.layer} (verdict)", counts_html(winner))]
        facts.append(
            (f"Runner-up: {found.runner_up.layer}", counts_html(found.runner_up))
            if found.runner_up
            else ("Runner-up", "none: no other layer compared")
        )
        out.append(
            f'<p><strong><a class="win" href="#{esc(winner.layer)}">'
            f"{esc(layer_title(winner.layer))}</a>"
            f"</strong>, {esc(adds)} {packages}.</p>\n"
            + _facts(facts)
            + f"<p>{esc(_decided(found))} Summed over "
            + esc(", ".join(scenario_label(s) for s in found.scenarios))
            + ".</p>\n"
        )
        if found.not_compared:
            out.append(
                f"<p>Not compared, not measured on every scenario: "
                f"{esc(', '.join(found.not_compared))}.</p>\n"
            )
        if found.pre_release:
            names = ", ".join(_package(p) for p in found.pre_release)
            out.append(
                f"<p><strong>Pre-release.</strong> {names}: expect changes between releases.</p>\n"
            )
    out.append(
        "<p>Telemetry only: the verdict says nothing about overhead, maintenance, or combining "
        f'layers. <a href="#{METHOD}">How this is chosen</a>.</p>\n</section>\n'
    )
    return "".join(out)


def verdict_method() -> str:
    order = "; ".join(layer_title(layer) for layer in LAYER_PREFERENCE)
    return (
        f'<section aria-labelledby="{METHOD}">\n<h2 id="{METHOD}">How the verdict is chosen</h2>\n'
        "<ol>\n"
        "<li>Only layers measured on every scenario of the subject are compared, so a layer "
        "cannot win by having fewer scenarios measured.</li>\n"
        "<li>The layer with the most capability passes, summed over those scenarios, wins. "
        "Fail, missing, flaky and error do not count.</li>\n"
        "<li>A tie goes to the layer with more conformance passes.</li>\n"
        f"<li>A tie on both goes to the earlier layer in this order: {esc(order)}.</li>\n"
        "</ol>\n"
        "<p>The winner is flagged as a pre-release when a package it adds (for a native layer, "
        "the subject itself) has a pre-release version, such as 1.3b0 or 2.0rc1. The verdict "
        "covers telemetry only: not overhead, not maintenance, not layers used together. It is "
        "computed from the committed results when the page is built.</p>\n</section>\n"
    )


def verdict_line(subject: str, found: Verdict | None) -> str:
    href = f"{subject_file(subject)}#verdict"
    if found is None:
        return f'<p>Verdict: none (<a href="{esc(href)}">why</a>).</p>\n'
    flag = ", pre-release" if found.pre_release else ""
    return (
        f'<p>Verdict: <a class="win" href="{esc(href)}">'
        f"{esc(layer_title(found.winner.layer))}</a>, "
        f"{counts_html(found.winner)}{esc(flag)}.</p>\n"
    )


# --- the subject page (view 2: "I've chosen my SDK") -----------------------------------------


def _layer_rows(entries: Sequence[Entry]) -> list[tuple[str, Doc]]:
    """The checks scored at a layer, in area order, with their rubric definition."""
    rows: dict[str, Doc] = {}
    for entry in entries:
        definitions = rubric_checks(entry)
        for check in entry.result["checks"]:
            rows.setdefault(check["id"], definitions[check["id"]])
    return sorted(rows.items(), key=lambda item: check_order(item[0]))


def _cell(layer: str, check_id: str, scenario: Scenario, entry: Entry | None) -> str:
    found = {c["id"]: c for c in entry.result["checks"]} if entry else {}
    if check_id not in found:
        return (
            '<td class="absent"><span aria-hidden="true">—</span>'
            '<span class="sr">not part of this scenario</span></td>'
        )
    check = found[check_id]
    conformance = check["conformance"]["outcome"] if check["conformance"] else None
    target = f"{layer}-{check_id}-{scenario_anchor(scenario)}"
    return (
        f'<td><a class="cell" href="#{esc(target)}">'
        f"{badge('capability', check['capability']['outcome'])}"
        f"{badge('conformance', conformance)}</a></td>"
    )


def _matrix(layer: str, scenarios: Sequence[Scenario], by_scenario: dict[Scenario, Entry]) -> str:
    rows = _layer_rows([by_scenario[s] for s in scenarios if s in by_scenario])
    head = "".join(f'<th scope="col">{esc(scenario_label(s))}</th>' for s in scenarios)
    out = [
        f'<div class="scroll" role="region" aria-labelledby="{esc(layer)}-caption" tabindex="0">\n'
        f'<table>\n<caption id="{esc(layer)}-caption">Checks at {esc(layer)} by scenario. '
        "Each cell shows capability, then conformance, and links to the detail.</caption>\n"
        f'<thead><tr><th scope="col">Check</th>{head}</tr></thead>\n'
    ]
    for prefix in sorted({area(c) for c, _ in rows}, key=lambda a: check_order(a + ".")):
        out.append(
            f'<tbody>\n<tr><th scope="rowgroup" colspan="{len(scenarios) + 1}">'
            f"{esc(AREA_TITLES.get(prefix, prefix))}</th></tr>\n"
        )
        for check_id, definition in rows:
            if area(check_id) != prefix:
                continue
            cells = "".join(_cell(layer, check_id, s, by_scenario.get(s)) for s in scenarios)
            out.append(
                f'<tr><th scope="row"><a href="#{esc(layer)}-{esc(check_id)}">'
                f"{esc(definition['title'])}</a><br>{_code(check_id)}</th>{cells}</tr>\n"
            )
        out.append("</tbody>\n")
    out.append("</table>\n</div>\n")
    return "".join(out)


def _axis_detail(axis: str, outcome: Doc | None) -> str:
    if outcome is None:
        return badge(axis, None)
    parts = [badge(axis, outcome["outcome"])]
    if "observed" in outcome:
        parts.append(f'<span class="note">Observed: {esc(outcome["observed"])}</span>')
    if "per_repeat" in outcome:
        repeats = ", ".join(
            f"{n + 1}: {OUTCOMES[o][1]}" for n, o in enumerate(outcome["per_repeat"])
        )
        parts.append(f'<span class="note">Per repeat: {esc(repeats)}</span>')
    return "".join(parts)


def _details(layer: str, scenarios: Sequence[Scenario], by_scenario: dict[Scenario, Entry]) -> str:
    rows = _layer_rows([by_scenario[s] for s in scenarios if s in by_scenario])
    out = [f'<h3 id="{esc(layer)}-details">Check details, {esc(layer)}</h3>\n']
    for check_id, definition in rows:
        probe = definition["probe"]
        aliases = probe.get("aliases", [])
        alias_text = (
            "<br>".join(f"{_code(a['name'])} ({esc(a['source'])})" for a in aliases)
            if aliases
            else "none"
        )
        backing = definition["spec_backing"]
        facts = [
            ("What is checked", esc(what_is_checked(definition))),
            ("Spec backing", esc(backing)),
        ]
        if probe["type"] in ("span_attribute", "metric"):
            facts.append(("Other names that count for capability", alias_text))
        body: list[str] = []
        for scenario in scenarios:
            entry = by_scenario.get(scenario)
            found = {c["id"]: c for c in entry.result["checks"]} if entry else {}
            if check_id not in found:
                continue
            check = found[check_id]
            api = manifest_api(entry.result["scenario"]) if entry else DEFAULT_API
            body.append(
                f'<tr id="{esc(layer)}-{esc(check_id)}-{esc(scenario_anchor(scenario))}">'
                f'<th scope="row">{esc(scenario_label(scenario))}</th>'
                f"<td>{esc(expected(definition, scenario, api))}</td>"
                f"<td>{_axis_detail('capability', check['capability'])}</td>"
                f"<td>{_axis_detail('conformance', check['conformance'])}</td></tr>\n"
            )
        out.append(
            f'<section class="check" id="{esc(layer)}-{esc(check_id)}" '
            f'aria-labelledby="{esc(layer)}-{esc(check_id)}-title">\n'
            f'<h4 id="{esc(layer)}-{esc(check_id)}-title">{esc(definition["title"])} '
            f"{_code(check_id)}</h4>\n{_facts(facts)}"
            f'<div class="scroll" role="region" aria-label="{esc(check_id)} at {esc(layer)}" '
            'tabindex="0">\n<table>\n'
            f"<caption>{esc(check_id)} at {esc(layer)}, per scenario</caption>\n"
            '<thead><tr><th scope="col">Scenario</th><th scope="col">Expected</th>'
            '<th scope="col">Capability</th><th scope="col">Conformance</th></tr></thead>\n'
            f"<tbody>\n{''.join(body)}</tbody>\n</table>\n</div>\n"
            f'<p><a href="#{esc(layer)}">Back to the {esc(layer)} matrix</a></p>\n</section>\n'
        )
    return "".join(out)


def _scenarios_of(entries: Iterable[Entry]) -> list[Scenario]:
    return sorted({e.scenario for e in entries})


def subject_page(subject: str, entries: Sequence[Entry], evidence_url: str | None = None) -> bytes:
    first = entries[0].manifests[0]["subject"]
    scenarios = _scenarios_of(entries)
    layers = sorted({e.layer for e in entries})
    nav = "".join(
        f'<li><a href="#{esc(layer)}">{esc(layer)}: {esc(LAYERS.get(layer, layer))}</a></li>'
        for layer in layers
    )
    scenario_facts = _facts(
        (scenario_label(s), esc(load_scenario(*s)["description"])) for s in scenarios
    )
    body = [
        f"<h1>{esc(subject)}</h1>\n",
        f"<p>{_package(first['package'])}, {esc(first['language'])}. What telemetry you get "
        "from it at each layer, measured against a scripted mock model that knows the true "
        "values of every call.</p>\n",
        notice(),
        verdict_section(verdict(entries)),
        f'<nav aria-label="Layers"><ul>{nav}</ul></nav>\n',
        legend(),
        verdict_method(),
        '<section aria-labelledby="scenarios">\n<h2 id="scenarios">Scenarios</h2>\n',
        scenario_facts,
        "</section>\n",
    ]
    for layer in layers:
        by_scenario = {e.scenario: e for e in entries if e.layer == layer}
        packages = by_scenario[min(by_scenario)].manifests[0]["layer"]["packages"]
        adds = (
            "Adds " + ", ".join(_package(p) for p in packages) + "."
            if packages
            else "Adds no packages."
        )
        counts = "".join(
            f"<li><strong>{esc(scenario_label(s))}</strong>: "
            f"{headline_html(by_scenario[s].result)}</li>"
            for s in scenarios
            if s in by_scenario
        )
        body.append(
            f'<section aria-labelledby="{esc(layer)}">\n'
            f'<h2 id="{esc(layer)}">{esc(layer)}: {esc(LAYERS.get(layer, layer))}</h2>\n'
            f"<p>{adds}</p>\n"
            f'<ul aria-label="Passing checks at {esc(layer)}">{counts}</ul>\n'
            f"{_matrix(layer, scenarios, by_scenario)}"
            f"{_details(layer, scenarios, by_scenario)}</section>\n"
        )
    crumbs = f'<a href="../{INDEX_PAGE}">canitrace</a> / {esc(subject)}'
    return page(
        f"{subject}: canitrace",
        crumbs,
        "".join(body),
        provenance(entries, None, evidence_url),
    )


# --- the index page -------------------------------------------------------------------------


def subject_file(subject: str) -> str:
    return f"{SUBJECT_DIR}/{subject}.html"


def index_page(subjects: dict[str, list[Entry]], evidence_url: str | None = None) -> bytes:
    body = [
        "<h1>canitrace</h1>\n",
        "<p>What telemetry AI SDKs and frameworks emit, measured against a scripted mock model "
        "in a sealed sandbox and scored against the OpenTelemetry GenAI semantic conventions. "
        "Choose a subject to see, per layer, what you get.</p>\n",
        notice(),
    ]
    for subject, entries in sorted(subjects.items()):
        first = entries[0].manifests[0]["subject"]
        scenarios = _scenarios_of(entries)
        head = "".join(f'<th scope="col">{esc(scenario_label(s))}</th>' for s in scenarios)
        rows: list[str] = []
        for layer in sorted({e.layer for e in entries}):
            by_scenario = {e.scenario: e for e in entries if e.layer == layer}
            cells = "".join(
                f"<td>{headline_html(by_scenario[s].result)}</td>"
                if s in by_scenario
                else '<td class="absent">not measured</td>'
                for s in scenarios
            )
            rows.append(
                f'<tr><th scope="row"><a href="{esc(subject_file(subject))}#{esc(layer)}">'
                f"{esc(layer)}</a> {esc(LAYERS.get(layer, ''))}</th>{cells}</tr>\n"
            )
        body.append(
            f'<section aria-labelledby="s-{esc(subject)}">\n'
            f'<h2 id="s-{esc(subject)}"><a href="{esc(subject_file(subject))}">{esc(subject)}</a>'
            f"</h2>\n<p>{_package(first['package'])}, {esc(first['language'])}.</p>\n"
            f"{verdict_line(subject, verdict(entries))}"
            f'<div class="scroll" role="region" aria-labelledby="s-{esc(subject)}-caption" '
            'tabindex="0">\n<table>\n'
            f'<caption id="s-{esc(subject)}-caption">Passing checks of {esc(subject)}, '
            "per layer and scenario</caption>\n"
            f'<thead><tr><th scope="col">Layer</th>{head}</tr></thead>\n'
            f"<tbody>\n{''.join(rows)}</tbody>\n</table>\n</div>\n</section>\n"
        )
    every = [e for _, entries in sorted(subjects.items()) for e in entries]
    return page(
        "canitrace",
        '<a href="index.html" aria-current="page">canitrace</a>',
        "".join(body),
        provenance(every, subject_file, evidence_url),
    )


def render(entries: Sequence[Entry], evidence_url: str | None = None) -> dict[str, bytes]:
    """Every page of the site by its path, from the committed result entries.

    With ``evidence_url``, the base under which release assets are downloaded
    (``https://github.com/OWNER/NAME/releases/download``), every evidence digest links to its
    bundle (ADR-0024).
    """
    subjects: dict[str, list[Entry]] = {}
    for entry in sorted(entries, key=lambda e: (e.subject_id, e.layer, e.scenario)):
        subjects.setdefault(entry.subject_id, []).append(entry)
    pages = {INDEX_PAGE: index_page(subjects, evidence_url)}
    for subject, group in subjects.items():
        pages[subject_file(subject)] = subject_page(subject, group, evidence_url)
    return dict(sorted(pages.items()))
