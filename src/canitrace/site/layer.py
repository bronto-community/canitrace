"""Level 4: one setup of one subject, check by scenario, with every detail and the provenance
(ADR-0014, ADR-0027). This is the earlier subject page, split per setup."""

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any, cast

from canitrace.catalogue import Subject
from canitrace.evidence import bundle_name, release_tag
from canitrace.results import Entry
from canitrace.rubric import (
    DEFAULT_API,
    load_rubric,
    load_scenario,
    manifest_api,
    tool_calls,
    truth_keys,
    unreported_keys,
)
from canitrace.scoring_v2 import derived_truth
from canitrace.site.checks import AREA_TITLES, area, check_order, semconv_text
from canitrace.site.icons import icon
from canitrace.site.markup import (
    INDEX_PAGE,
    LAYERS_PAGE,
    code,
    esc,
    facts,
    layer_page_path,
    page,
    plural,
    subject_name,
)
from canitrace.site.setups import setup
from canitrace.site.verdict import passes

Doc = dict[str, Any]
Scenario = tuple[str, int]

# What each outcome looks like: a symbol, a word and what it means (ADR-0009). Colour is a third
# cue, never the only one.
OUTCOMES: dict[str, tuple[str, str, str]] = {
    "pass": ("✓", "pass", "Present and correct."),
    "fail": ("✗", "fail", "Present but wrong: the value, type or placement."),
    "missing": ("○", "missing", "Expected and not emitted."),
    "not_applicable": (
        "\u2013",
        "n/a",
        "Declared not applicable to the subject in its reviewed catalogue entry, or a duplicate "
        "check on a run that recorded nothing it could count.",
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
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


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


def tally(result: Doc) -> tuple[int, int, int, int]:
    """Passes and scored checks per axis; not-applicable checks are not scored."""
    return (*passes(result, "capability"), *passes(result, "conformance"))


def headline(result: Doc) -> str:
    cap, cap_of, conf, conf_of = tally(result)
    return f"{cap}/{cap_of} capability, {conf}/{conf_of} conformance"


_ON = {"call": "the call span", "tool": "each tool span", "agent": "the root agent span"}
"""Which spans a check reads (rubric 2's ``span``; rubric 1 reads only call spans)."""

_DUPLICATES = {
    "export": "Each span is exported once: no span arrives twice under the same trace and span id.",
    "http_span": "At most one HTTP client span per request the mock received; more means the "
    "HTTP call is instrumented twice.",
    "metric": "GenAI metrics are recorded once per operation: no more data points than "
    "operations, and no token counter at a multiple of the true total.",
    "propagation": "At most one traceparent header per request the mock received; more means "
    "two instrumentations inject context.",
}


def _on(check: Doc) -> str:
    return _ON.get(check.get("span", "call"), _ON["call"])


def _measure_text(measured: Doc) -> str:
    text = f"{measured['metric']}, a {measured['instrument']} with unit {measured['unit']}"
    found = measured.get("filter")
    if found:
        value = found.get("value", "the call's")
        text += f", where {found['attribute']} is {value}"
    return text


def what_is_checked(check: Doc) -> str:
    probe = check["probe"]
    kind = probe["type"]
    span = check.get("span", "call")
    if kind == "span_attribute":
        return f"Span attribute {probe['attribute']} ({probe['value_type']}) on {_on(check)}."
    if kind == "metric":
        attributes = ", ".join(probe["required_attributes"]) or "none"
        return (
            f"Metric {probe['metric']}: a {probe['instrument']} with unit {probe['unit']}, "
            f"required attributes {attributes}."
        )
    if kind == "metric_readings":
        readings = [
            f"under {r['semconv']}, " + " and ".join(_measure_text(m) for m in r["measures"])
            for r in probe["readings"]
        ]
        return "Metric, under the names of either convention version: " + "; ".join(readings) + "."
    if kind == "span_kind":
        return f"Span kind of {_on(check)}."
    if kind == "span_name":
        return f"Name of {_on(check)}, in the form {probe['expect']}."
    if kind == "span_status":
        return "Status of the call span."
    if kind == "span_count":
        if span == "tool":
            return "Number of tool spans: one per tool call the model asked for."
        if span == "agent":
            return "Number of agent spans with no agent span above them."
        return "Number of call spans for each model call; catches double instrumentation."
    if kind == "duplicates":
        return _DUPLICATES.get(probe["of"], f"Duplicates of {probe['of']}.")
    if kind == "service_name":
        return "Resource attribute service.name of the call spans: the configured service name."
    if kind == "scope_name":
        return "Instrumentation scope of the call spans: it has a name."
    if kind == "span_tree":
        return (
            "One root agent span; every call span and tool span of the run is in its trace and "
            "descends from it."
        )
    return f"Probe {kind}."


def _units(check: Doc, known: Doc) -> list[tuple[str, Doc]]:
    """The truths a check compares against, one per unit it is scored on (rubric 2, ADR-0033):
    per turn for call spans, per tool call for tool spans, and the scenario's own otherwise."""
    span = check.get("span", "call")
    if span == "tool":
        return [
            (
                f"tool call {n}",
                {
                    **known,
                    "tool_name": call["name"],
                    **({"tool_call_id": call["id"]} if "id" in call else {}),
                },
            )
            for n, call in enumerate(tool_calls(known), 1)
        ]
    turns = cast(list[Doc], known.get("turns", []))
    if span == "call" and turns and check["probe"]["type"] in ("span_attribute", "span_name"):
        return [(f"turn {n}", {**known, **turn}) for n, turn in enumerate(turns, 1)]
    return [("", known)]


def _per_unit(check: Doc, known: Doc, render: Callable[[Doc], str]) -> str:
    """One expectation, or one per unit when the units differ."""
    units = [(label, render(truth)) for label, truth in _units(check, known)]
    if len({text for _, text in units}) <= 1:
        return units[0][1] if units else ""
    return "; ".join(f"{label}: {text}" for label, text in units)


def _attribute(probe: Doc, known: Doc) -> str:
    expect = probe["expect"]
    if "truth" in expect:
        key = expect["truth"]
        others = known.get("equivalents", {}).get(key, [])
        alternatives = "".join(f" or {json.dumps(v)}" for v in others)
        return f"{probe['attribute']} = {json.dumps(known[key])}{alternatives}"
    if "value" in expect:
        return f"{probe['attribute']} = {json.dumps(expect['value'])}"
    return f"{probe['attribute']} present"


def _metric_expect(metric: str, expect: Doc, known: Doc) -> str:
    if "count" in expect:
        return f"{plural(known[expect['count']], 'recording')} of {metric}"
    if "sum" in expect:
        return f"sum of {metric}: {known[expect['sum']]}"
    sums = expect["sum_by"]
    parts = [f"{sums['attribute']}={k}: {known[v]}" for k, v in sorted(sums["values"].items())]
    return f"sum of {metric} by " + ", ".join(parts)


def expected(
    check: Doc, scenario: Scenario, api: str = DEFAULT_API, agent_entrypoint: str = "agent"
) -> str:
    """What the scenario's truth makes the check expect."""
    probe = check["probe"]
    kind = probe["type"]
    known = derived_truth(truth(scenario, api), agent_entrypoint)
    unreported = sorted(truth_keys(check) & unreported_keys(known))
    if unreported:
        return f"nothing: the API does not report {', '.join(unreported)}"
    expect = probe.get("expect")
    if kind == "span_attribute":
        return _per_unit(check, known, lambda k: _attribute(probe, k))
    if kind == "metric":
        return _metric_expect(probe["metric"], probe["expect"], known)
    if kind == "metric_readings":
        return " or ".join(
            " and ".join(_metric_expect(m["metric"], m["expect"], known) for m in r["measures"])
            for r in probe["readings"]
        )
    if kind == "span_name":
        return _per_unit(
            check,
            known,
            lambda k: "name " + _PLACEHOLDER.sub(lambda m: str(k[m[1]]), cast(str, expect)),
        )
    if kind == "span_kind":
        return f"kind {expect}"
    if kind == "span_status":
        return f"status {expect}"
    if kind == "span_count":
        span = check.get("span", "call")
        if span == "tool":
            return plural(known["tool_calls"], "tool span")
        if span == "agent":
            return plural(cast(Doc, expect)["value"], "root agent span")
        return f"{plural(known['calls'], 'call span')} for {plural(known['calls'], 'call')}"
    if kind == "duplicates":
        if probe["of"] == "http_span":
            return f"at most {plural(known['calls'], 'HTTP client span')} to the mock"
        if probe["of"] == "propagation":
            return "at most 1 traceparent header per request"
        if probe["of"] == "metric":
            return "each operation recorded once"
        return "each span once"
    if kind == "service_name":
        return "the configured service.name"
    if kind == "scope_name":
        return "a named instrumentation scope"
    if kind == "span_tree":
        calls = plural(known["calls"], "call span")
        tools = plural(known.get("tool_calls", 0), "tool span")
        return f"{calls} and {tools} under one root agent span"
    return ""


# --- page parts -----------------------------------------------------------------------------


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
        '<details><summary id="legend">How to read this</summary><div class="prose">\n'
        "<p>Each check is scored on two axes, shown as two badges in every cell, capability "
        "first:</p>\n"
        f"<ul>{axes}</ul>\n"
        f'<dl class="legend">{rows}</dl>\n'
        "<p>Counts such as 9/12 are passes out of the checks scored on that axis; not-applicable "
        "checks are not scored. They are computed when the page is built.</p>\n</div></details>\n"
    )


def _distinct(values: Iterable[str]) -> list[str]:
    return sorted(set(values))


def _lines(values: Sequence[str]) -> str:
    """Several distinct values, one per line; a single value as it is."""
    if len(values) == 1:
        return values[0]
    return '<ul class="plain">' + "".join(f"<li>{v}</li>" for v in values) + "</ul>"


def _across(entries: Sequence[Entry], render: Callable[[Doc], str]) -> str:
    return _lines(_distinct(render(m) for e in entries for m in e.manifests))


def package_html(package: Doc) -> str:
    return f"{code(package['name'])} {esc(package['version'])} ({esc(package['ecosystem'])})"


def _layer_packages(manifest: Doc) -> str:
    packages = manifest["layer"]["packages"]
    if not packages:
        return "none (native)"
    return "<br>".join(package_html(p) for p in packages)


def _layer_config(manifest: Doc) -> str:
    config = manifest["layer"]["config"]
    if not config:
        return "none"
    return "<br>".join(code(f"{k}={json.dumps(v)}") for k, v in sorted(config.items()))


def _runtime(manifest: Doc) -> str:
    env = manifest["environment"]
    runtime = env["runtime"]
    return esc(f"{runtime['name']} {runtime['version']} on {env['os']}/{env['arch']}")


def _harness(manifest: Doc) -> str:
    harness = manifest["harness"]
    return f"{esc(harness['version'])} at commit {code(harness['commit'], 'digest')}"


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
    digest = code(evidence, "digest")
    if evidence_url is None:
        return f"<li>{digest}</li>"
    href = f"{evidence_url}/{release_tag(index, evidence)}/{bundle_name(evidence)}"
    return f'<li><a href="{esc(href)}">{digest}</a></li>'


def provenance(layer: str, entries: Sequence[Entry], evidence_url: str | None = None) -> str:
    """What every result on the page was computed from and measured with (ADR-0014)."""
    inputs = [e.result["inputs"] for e in entries]
    scorers = _distinct(
        f"{esc(i['scorer']['version'])} at commit {code(i['scorer']['commit'], 'digest')}"
        for i in inputs
    )
    out = [
        '<section class="prov" aria-labelledby="provenance">\n'
        '<h2 id="provenance">Provenance</h2>\n',
        f"<p>Built from {plural(len(entries), 'committed result')} and the packaged rubric and "
        "scenarios they name; nothing else is read. Evidence is named by its SHA-256 digest "
        f"(the digest of its evidence index); {evidence_note(evidence_url)}</p>\n",
        facts(
            [
                ("Rubric", _lines(_distinct(esc(i["rubric"]) for i in inputs))),
                (
                    "Semantic conventions",
                    esc(
                        semconv_text((i["rubric"] for i in inputs), (i["semconv"] for i in inputs))
                    ),
                ),
                ("Scorer", _lines(scorers)),
                (
                    "Subject package",
                    _across(entries, lambda m: package_html(m["subject"]["package"])),
                ),
                ("Layer", esc(f"{layer}, {setup(layer).detail}")),
                ("Layer packages", _across(entries, _layer_packages)),
                ("Layer configuration", _across(entries, _layer_config)),
                ("Runtime", _across(entries, _runtime)),
                (
                    "Image digest",
                    _across(entries, lambda m: code(m["environment"]["image_digest"], "digest")),
                ),
                (
                    "Lock",
                    _across(
                        entries,
                        lambda m: (
                            f"{esc(m['lock']['format'])} sha256 "
                            + code(m["lock"]["sha256"], "digest")
                        ),
                    ),
                ),
                ("Harness", _across(entries, _harness)),
            ]
        ),
    ]
    for entry in entries:
        times = sorted(m["created_at"] for m in entry.manifests)
        mocks = _across(
            [entry],
            lambda m: (
                f"{esc(m['mock']['version'])}, script sha256 "
                + code(m["mock"]["script_sha256"], "digest")
            ),
        )
        evidence = "".join(
            evidence_item(d, index, evidence_url)
            for d, index in zip(entry.result["inputs"]["evidence"], entry.indexes, strict=True)
        )
        out.append(f"<h3>{esc(scenario_label(entry.scenario))}</h3>\n")
        out.append(
            facts(
                [
                    ("Repeats", esc(len(entry.manifests))),
                    ("Measured", esc(f"{times[0]} to {times[-1]}")),
                    ("Mock", mocks),
                    ("Result sha256", code(entry.result_sha256, "digest")),
                    ("Evidence, per repeat", f"<ol>{evidence}</ol>"),
                ]
            )
        )
    out.append("</section>\n")
    return "".join(out)


def _layer_rows(entries: Sequence[Entry]) -> list[tuple[str, Doc]]:
    """The checks scored at a layer, in area order, with their rubric definition."""
    rows: dict[str, Doc] = {}
    for entry in entries:
        definitions = rubric_checks(entry)
        for check in entry.result["checks"]:
            rows.setdefault(check["id"], definitions[check["id"]])
    return sorted(rows.items(), key=lambda item: check_order(item[0]))


def _cell(check_id: str, scenario: Scenario, entry: Entry | None) -> str:
    found = {c["id"]: c for c in entry.result["checks"]} if entry else {}
    if check_id not in found:
        return (
            '<td class="absent"><span aria-hidden="true">—</span>'
            '<span class="sr">not part of this scenario</span></td>'
        )
    check = found[check_id]
    conformance = check["conformance"]["outcome"] if check["conformance"] else None
    target = f"{check_id}-{scenario_anchor(scenario)}"
    return (
        f'<td><a class="cell" href="#{esc(target)}">'
        f"{badge('capability', check['capability']['outcome'])}"
        f"{badge('conformance', conformance)}</a></td>"
    )


def _matrix(layer: str, scenarios: Sequence[Scenario], by_scenario: dict[Scenario, Entry]) -> str:
    rows = _layer_rows([by_scenario[s] for s in scenarios if s in by_scenario])
    head = "".join(f'<th scope="col">{esc(scenario_label(s))}</th>' for s in scenarios)
    out = [
        '<div class="scroll" role="region" aria-labelledby="matrix-caption" tabindex="0">\n'
        f'<table class="x">\n<caption id="matrix-caption">Checks at {esc(layer)} by scenario. '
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
            cells = "".join(_cell(check_id, s, by_scenario.get(s)) for s in scenarios)
            out.append(
                f'<tr><th scope="row"><a href="#{esc(check_id)}">'
                f"{esc(definition['title'])}</a><br>{code(check_id)}</th>{cells}</tr>\n"
            )
        out.append("</tbody>\n")
    out.append("</table>\n</div>\n")
    return "".join(out)


def _axis_detail(axis: str, outcome: Doc | None) -> str:
    if outcome is None:
        return badge(axis, None)
    parts = [badge(axis, outcome["outcome"])]
    if "observed" in outcome:
        parts.append(f'<span class="obs">Observed: {esc(outcome["observed"])}</span>')
    if "per_repeat" in outcome:
        repeats = ", ".join(
            f"{n + 1}: {OUTCOMES[o][1]}" for n, o in enumerate(outcome["per_repeat"])
        )
        parts.append(f'<span class="obs">Per repeat: {esc(repeats)}</span>')
    return "".join(parts)


def _details(
    layer: str,
    scenarios: Sequence[Scenario],
    by_scenario: dict[Scenario, Entry],
    agent_entrypoint: str = "agent",
) -> str:
    rows = _layer_rows([by_scenario[s] for s in scenarios if s in by_scenario])
    out = ['<h2 id="details" style="margin-top:2.4rem">Check details</h2>\n']
    for check_id, definition in rows:
        probe = definition["probe"]
        aliases = probe.get("aliases", [])
        alias_text = (
            "<br>".join(f"{code(a['name'])} ({esc(a['source'])})" for a in aliases)
            if aliases
            else "none"
        )
        backing = definition["spec_backing"]
        pairs = [
            ("What is checked", esc(what_is_checked(definition))),
            ("Spec backing", esc(backing)),
        ]
        if probe["type"] in ("span_attribute", "metric") or aliases:
            pairs.append(("Other names that count for capability", alias_text))
        body: list[str] = []
        for scenario in scenarios:
            entry = by_scenario.get(scenario)
            found = {c["id"]: c for c in entry.result["checks"]} if entry else {}
            if check_id not in found:
                continue
            check = found[check_id]
            api = manifest_api(entry.result["scenario"]) if entry else DEFAULT_API
            body.append(
                f'<tr id="{esc(check_id)}-{esc(scenario_anchor(scenario))}">'
                f'<th scope="row">{esc(scenario_label(scenario))}</th>'
                f"<td>{esc(expected(definition, scenario, api, agent_entrypoint))}</td>"
                f"<td>{_axis_detail('capability', check['capability'])}</td>"
                f"<td>{_axis_detail('conformance', check['conformance'])}</td></tr>\n"
            )
        out.append(
            f'<section class="check" id="{esc(check_id)}" '
            f'aria-labelledby="{esc(check_id)}-title">\n'
            f'<h4 id="{esc(check_id)}-title">{esc(definition["title"])} '
            f"{code(check_id)}</h4>\n{facts(pairs)}"
            f'<div class="scroll" role="region" aria-label="{esc(check_id)} at {esc(layer)}" '
            'tabindex="0">\n<table class="x">\n'
            f"<caption>{esc(check_id)} at {esc(layer)}, per scenario</caption>\n"
            '<thead><tr><th scope="col">Scenario</th><th scope="col">Expected</th>'
            '<th scope="col">Capability</th><th scope="col">Conformance</th></tr></thead>\n'
            f"<tbody>\n{''.join(body)}</tbody>\n</table>\n</div>\n"
            '<p class="small"><a href="#matrix">Back to the matrix</a></p>\n</section>\n'
        )
    return "".join(out)


def layer_page(
    subject: Subject,
    layer: str,
    entries: Sequence[Entry],
    scenarios: Sequence[Scenario],
    evidence_url: str | None = None,
    base_url: str | None = None,
) -> bytes:
    """Every check of one setup by scenario: today's matrix, details and provenance."""
    by_scenario = {e.scenario: e for e in entries}
    first = entries[0].manifests[0]
    packages = first["layer"]["packages"]
    adds = (
        "Adds " + ", ".join(package_html(p) for p in packages) + "."
        if packages
        else "Adds no packages."
    )
    counts = "".join(
        f"<li><b>{esc(scenario_label(s))}</b>: {esc(headline(by_scenario[s].result))}</li>"
        for s in scenarios
        if s in by_scenario
    )
    description = subject.layers[layer].description if layer in subject.layers else ""
    name = subject_name(subject)
    body = (
        f'<p class="crumbs"><a href="../../{INDEX_PAGE}">All SDKs</a> / '
        f'<a href="{INDEX_PAGE}">{esc(name)}</a> / '
        f'<a href="{LAYERS_PAGE}">Every setup</a> / {esc(layer)}</p>\n'
        '<section class="layer-head rise">\n'
        f'<span class="label accent">{esc(layer)} · {esc(setup(layer).detail)}</span>\n'
        f"<h1>{esc(setup(layer).name)}</h1>\n"
        f"<p>{esc(name)}: {package_html(first['subject']['package'])}. {adds}</p>\n"
        f"<p>{esc(description)}</p>\n"
        f'<ul class="counts" aria-label="Passing checks at {esc(layer)}">{counts}</ul>\n'
        "</section>\n"
        f"{legend()}"
        f'<h2 id="matrix" style="margin-top:2rem">{icon("checked")} Checks by scenario</h2>\n'
        f"{_matrix(layer, scenarios, by_scenario)}"
        f"{_details(layer, scenarios, by_scenario, subject.agent_entrypoint)}"
        '<section aria-labelledby="scenarios">\n<h2 id="scenarios" style="margin-top:2.4rem">'
        "Scenarios</h2>\n"
        + facts(
            (scenario_label(s), esc(load_scenario(*s)["description"]))
            for s in scenarios
            if s in by_scenario
        )
        + "</section>\n"
        + provenance(layer, [by_scenario[s] for s in scenarios if s in by_scenario], evidence_url)
    )
    footer = (
        f'<p><a href="{INDEX_PAGE}">{esc(name)}</a> · <a href="../../{INDEX_PAGE}">All SDKs</a>'
        "</p>\n"
    )
    return page(
        f"{layer}, {name}: canitrace",
        "../../",
        body,
        footer,
        description=(
            f"Setup {layer} of {name}: which OpenTelemetry GenAI checks it passes, "
            "scenario by scenario, with the inputs and evidence of each run."
        ),
        path=layer_page_path(subject.id, layer),
        base_url=base_url,
    )
