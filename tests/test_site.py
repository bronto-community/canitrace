"""The static site (ADR-0014, ADR-0027): golden pages, escaping, scripts, determinism, the CLI."""

import copy
import os
import shutil
from dataclasses import replace
from html.parser import HTMLParser
from importlib import resources
from pathlib import Path

import pytest

from canitrace.catalogue import CATALOGUE_DIR, load_subject
from canitrace.results import Entry, load_results
from canitrace.site import MARKER, SiteError, build, write
from canitrace.site import __main__ as cli
from canitrace.site.agents import SCHEMA_FILES
from canitrace.site.pages import ASSETS, headline, render
from canitrace.site.start import SCRIPTS
from canitrace.site.verdict import LAYER_PREFERENCE, is_pre_release, verdict
from tests.results_helpers import (
    HOSTILE,
    HOSTILE_ESCAPED,
    REPO,
    RESULTS,
    copy_results,
    showcase,
    showcase_catalogue,
)

GOLDEN = REPO / "tests" / "fixtures" / "golden" / "site"
TEXT = (".html", ".md", ".txt", ".json")


def _golden_files(pages: dict[str, bytes]) -> dict[str, bytes]:
    """The files a golden snapshot holds: what the build writes, without the vendored assets
    and the schema copies, which tests compare with their packaged copies, and without the
    subject documents, which tests compare with the golden recipes (test_site_agents)."""
    skip = (*ASSETS, *SCHEMA_FILES)
    return {
        p: d
        for p, d in pages.items()
        if p.endswith(TEXT) and p not in skip and not p.startswith("api/v1/subjects/")
    }


def _check_golden(name: str, pages: dict[str, bytes]) -> None:
    directory = GOLDEN / name
    files = _golden_files(pages)
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        if directory.exists():
            shutil.rmtree(directory)
        for path, data in files.items():
            (directory / path).parent.mkdir(parents=True, exist_ok=True)
            (directory / path).write_bytes(data)
    found = sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file())
    assert found == sorted(files), "rerun with CANITRACE_UPDATE_GOLDEN=1"
    for path, data in files.items():
        assert (directory / path).read_bytes() == data, "rerun with CANITRACE_UPDATE_GOLDEN=1"


def _showcase(tmp_path: Path) -> dict[str, bytes]:
    return build(
        showcase(tmp_path / "results"), catalogue=showcase_catalogue(tmp_path / "catalogue")
    )


def test_golden_pages_of_the_committed_results() -> None:
    _check_golden("committed", build(RESULTS))


def test_golden_pages_of_every_outcome(tmp_path: Path) -> None:
    _check_golden("showcase", _showcase(tmp_path))


def _html(pages: dict[str, bytes]) -> dict[str, bytes]:
    return {p: d for p, d in pages.items() if p.endswith(".html")}


# --- escaping and what the pages may contain ------------------------------------------------


class _Collect(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: set[str] = set()
        self.attributes: set[str] = set()
        self.links: list[str] = []
        self.text: list[str] = []
        self.scripts: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        self._in_script = tag == "script"
        for name, value in attrs:
            self.attributes.add(name)
            if name in ("href", "src", "action"):
                self.links.append(value or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self.scripts.append(data)
        else:
            self.text.append(data)


def _parse(data: bytes) -> _Collect:
    parser = _Collect()
    parser.feed(data.decode("utf-8"))
    parser.close()
    return parser


def test_untrusted_text_renders_inert(tmp_path: Path) -> None:
    pages = _showcase(tmp_path)
    layer = pages["subjects/example-sdk/L2.html"].decode("utf-8")
    assert HOSTILE_ESCAPED in layer  # the observed note and the layer setting
    subject = pages["subjects/example-sdk/index.html"].decode("utf-8")
    assert HOSTILE_ESCAPED in subject  # the family title from the catalogue, and the gap note
    assert HOSTILE_ESCAPED.lower() in pages["index.html"].decode("utf-8")  # the search text
    for path, data in _html(pages).items():
        text = data.decode("utf-8")
        parsed = _parse(data)
        assert not {a for a in parsed.attributes if a.startswith("on")}, path
        assert HOSTILE not in text, path
    # Escaped, the note still reads as the text that was observed.
    assert HOSTILE in "".join(_parse(pages["subjects/example-sdk/L2.html"]).text)


def test_only_the_start_page_runs_code_and_only_its_two_scripts() -> None:
    # ADR-0014, amended: search and copying the prompt, inline, nothing loaded.
    for path, data in _html(build(RESULTS)).items():
        parsed = _parse(data)
        if path == "index.html":
            assert data.decode("utf-8").count("<script") == len(SCRIPTS)
            expected = [s.removeprefix("<script>").removesuffix("</script>\n") for s in SCRIPTS]
            assert parsed.scripts == expected
        else:
            assert "script" not in parsed.tags, path


def test_pages_fetch_nothing_and_link_only_within_the_site() -> None:
    pages = build(RESULTS)
    for path, data in _html(pages).items():
        parsed = _parse(data)
        assert {"link", "img", "iframe", "object"}.isdisjoint(parsed.tags), path
        assert "src" not in parsed.attributes
        for link in parsed.links:
            assert "://" not in link, (path, link)
            assert not link.startswith("//"), (path, link)
            target = link.split("#", 1)[0]
            if target:
                resolved = (Path("/site") / path).parent.joinpath(target).resolve()
                assert resolved.relative_to("/site").as_posix() in pages, (path, link)
        # Fonts come from the site itself, relative to the page.
        for font in ("RadioCanadaBig-wght.woff2", "GeistMono-wght.woff2"):
            depth = "../" * path.count("/")
            assert f"url({depth}fonts/{font})" in data.decode("utf-8"), path


def test_every_anchor_link_has_a_target(tmp_path: Path) -> None:
    for pages in (build(RESULTS), _showcase(tmp_path)):
        for path, data in _html(pages).items():
            text = data.decode("utf-8")
            for link in _parse(data).links:
                page_path, _, anchor = link.partition("#")
                if not anchor:
                    continue
                target = (
                    path
                    if not page_path
                    else ((Path("/site") / path).parent.joinpath(page_path).resolve())
                    .relative_to("/site")
                    .as_posix()
                )
                assert f'id="{anchor}"' in pages[target].decode("utf-8"), (path, link)
            assert text.count("<table") == text.count("<caption")


def test_tables_are_labelled_for_assistive_technology() -> None:
    for data in _html(build(RESULTS)).values():
        text = data.decode("utf-8")
        assert '<html lang="en">' in text
        assert 'name="viewport"' in text
        assert "<th>" not in text, "every header cell has a scope"


def test_vendored_assets_ship_unchanged_with_their_licences() -> None:
    pages = build(RESULTS)
    for name in ASSETS:
        packaged = resources.files("canitrace.site").joinpath("assets", *name.split("/"))
        assert pages[name] == packaged.read_bytes()
    for name in ("fonts/OFL-RadioCanadaBig.txt", "fonts/OFL-GeistMono.txt"):
        assert b"SIL OPEN FONT LICENSE Version 1.1" in pages[name]
    assert pages["licenses/lucide.txt"].startswith(b"ISC License")
    assert pages["fonts/RadioCanadaBig-wght.woff2"][:4] == b"wOF2"
    assert pages["fonts/GeistMono-wght.woff2"][:4] == b"wOF2"


# --- the start page -------------------------------------------------------------------------


def test_one_card_per_measured_subject() -> None:
    pages = build(RESULTS)
    index = pages["index.html"].decode("utf-8")
    subjects = sorted({e.subject_id for e in load_results(RESULTS)})
    assert {"bedrock-node", "vercel-ai-node"} <= set(subjects)
    for subject in subjects:
        assert index.count(f'href="subjects/{subject}/index.html"') == 1, subject
    assert index.count('<li class="rise"') == len(subjects)
    # The runtime filter has a chip per runtime and works without scripts.
    assert 'id="l-python"' in index
    assert 'id="l-node"' in index
    assert "body:has(#l-node:checked) .grid&gt;li" not in index
    assert "body:has(#l-node:checked) .grid>li:not([data-runtime=node])" in index


def test_the_prompt_names_instrument_md_under_the_base_url() -> None:
    index = build(RESULTS, base_url="https://example.org/canitrace")["index.html"].decode()
    assert (
        "Instrument this repo&#x27;s AI calls with OpenTelemetry by following "
        "https://example.org/canitrace/<wbr>instrument.md</code>"
    ) in index
    without = build(RESULTS)["index.html"].decode("utf-8")
    assert "by following instrument.md</code>" in without
    with pytest.raises(SiteError, match="base URL"):
        build(RESULTS, base_url="https://example.org/")


def test_agent_files_are_published() -> None:
    # ADR-0027, Phase 5: the files for coding agents replace the placeholders.
    pages = build(RESULTS)
    for name in ("instrument.md", "llms.txt"):
        text = pages[name].decode("utf-8")
        assert "work in progress" not in text
        assert "api/v1/index.json" in text
    assert "api/v1/index.json" in pages


# --- what the pages say ---------------------------------------------------------------------


def test_headline_counts_are_computed_from_the_outcomes() -> None:
    by_place = {(e.subject_id, e.layer, e.scenario[0]): e.result for e in load_results(RESULTS)}
    openai_l3 = by_place[("openai-python", "L3", "chat.basic")]
    assert headline(openai_l3) == "19/19 capability, 12/12 conformance"
    # No telemetry at all, and no duplicates: dup.http_span and dup.propagation pass.
    openai_l0 = by_place[("openai-python", "L0", "chat.error")]
    assert headline(openai_l0) == "2/15 capability, 0/8 conformance"
    langchain_l1 = by_place[("langchain-python", "L1", "chat.basic")]
    assert headline(langchain_l1) == "10/19 capability, 4/12 conformance"
    langchain_l3 = by_place[("langchain-python", "L3", "chat.basic")]
    assert headline(langchain_l3) == "19/19 capability, 12/12 conformance"
    pydantic_ai_l1 = by_place[("pydantic-ai-python", "L1", "chat.basic")]
    assert headline(pydantic_ai_l1) == "18/19 capability, 11/12 conformance"


def test_not_applicable_is_not_scored(tmp_path: Path) -> None:
    (entry,) = load_results(showcase(tmp_path / "results"))
    # 19 checks, one not applicable; 12 with a conformance axis, one not applicable.
    assert headline(entry.result) == "15/18 capability, 8/11 conformance"


def test_each_setup_page_names_every_input() -> None:
    entries = load_results(RESULTS)
    pages = build(RESULTS)
    for entry in [e for e in entries if e.subject_id == "openai-python"]:
        page = pages[f"subjects/openai-python/{entry.layer}.html"].decode("utf-8")
        provenance = page.split('id="provenance"', 1)[1]
        assert entry.result_sha256 in provenance
        for evidence in entry.result["inputs"]["evidence"]:
            assert evidence in provenance
        for manifest in entry.manifests:
            assert manifest["environment"]["image_digest"] in provenance
            assert manifest["harness"]["commit"] in provenance
            for package in manifest["layer"]["packages"]:
                assert package["name"] in provenance
        assert entry.result["inputs"]["scorer"]["commit"] in provenance


def test_evidence_links_to_its_bundle() -> None:
    url = "https://github.com/OWNER/NAME/releases/download"
    pages = build(RESULTS, url)
    page = pages["subjects/anthropic-node/OBI.html"].decode("utf-8")
    assert f'href="{url}/evidence-' in page
    assert "/releases/download" not in build(RESULTS)["subjects/anthropic-node/OBI.html"].decode()


def test_the_site_refuses_a_catalogue_that_no_longer_matches(tmp_path: Path) -> None:
    catalogue = tmp_path / "subjects"
    shutil.copytree(CATALOGUE_DIR, catalogue)
    lock = catalogue / "openai-python" / "L3" / "requirements.txt"
    lock.write_text(lock.read_text("utf-8") + "# changed after the measurement\n", "utf-8")
    with pytest.raises(SiteError, match="openai-python L3: the lock differs"):
        build(RESULTS, catalogue=catalogue)


# --- the verdict (ADR-0020) ---------------------------------------------------------------


def _subject(subject: str) -> list[Entry]:
    return [e for e in load_results(RESULTS) if e.subject_id == subject]


def test_verdicts_of_the_committed_results() -> None:
    subjects = sorted({e.subject_id for e in load_results(RESULTS)})
    found = {s: verdict(_subject(s), load_subject(s).beta) for s in subjects}
    summary = {
        s: (v.winner.layer, v.decided_by, v.runner_up and v.runner_up.layer, v.is_pre_release)
        for s, v in found.items()
        if v is not None
    }
    assert summary == {
        "anthropic-node": ("OBI", "capability", "L0", True),
        "anthropic-python": ("L3", "capability", "OBI", True),
        "azure-openai-python": ("L3", "capability", "L3-auto", True),
        "bedrock-java": ("L3", "preference", "L3-auto", True),
        "bedrock-node": ("L3", "capability", "L3-auto", False),
        "bedrock-python": ("L3", "conformance", "L3-auto", True),
        "gemini-python": ("OBI", "capability", "L3-auto", False),
        "langchain-python": ("L3", "capability", "OBI", True),
        "langgraph-python": ("OBI", "capability", "L1", False),
        "openai-java": ("OBI", "capability", "L3-auto", False),
        "openai-node": ("OBI", "capability", "L3-auto", False),
        "openai-python": ("L3", "capability", "OBI", True),
        "spring-ai-java": ("OBI", "capability", "L0", False),
        "vercel-ai-node": ("L2", "capability", "OBI", False),
        "pydantic-ai-python": ("L1", "preference", "L2", False),
    }
    # anthropic-node runs agent.loop on a beta API: pre-release without a pre-release package.
    anthropic_node = found["anthropic-node"]
    assert anthropic_node is not None
    assert anthropic_node.beta
    assert not anthropic_node.pre_release
    pydantic_ai = found["pydantic-ai-python"]
    assert pydantic_ai is not None
    assert pydantic_ai.runner_up is not None
    # The SDK's own instrumentation, at L1 and L2, scores the same; L1 comes first.
    assert (pydantic_ai.winner.capability, pydantic_ai.winner.conformance) == (97, 60)
    assert (pydantic_ai.runner_up.capability, pydantic_ai.runner_up.conformance) == (97, 60)
    assert pydantic_ai.native
    openai = found["openai-python"]
    assert openai is not None
    assert (openai.winner.capability, openai.winner.capability_of) == (73, 73)
    assert (openai.winner.conformance, openai.winner.conformance_of) == (45, 45)
    # OBI misses checks L3 passes.
    assert openai.runner_up is not None
    assert (openai.runner_up.capability, openai.runner_up.conformance) == (69, 45)


def test_every_committed_layer_has_a_preference() -> None:
    assert {e.layer for e in load_results(RESULTS)} <= set(LAYER_PREFERENCE)
    assert LAYER_PREFERENCE.index("L3") < LAYER_PREFERENCE.index("OBI")


def _with_capability(entry: Entry, outcome: str, count: int) -> Entry:
    """The entry with the capability outcome of its first ``count`` passing checks replaced."""
    result = copy.deepcopy(entry.result)
    for check in [c for c in result["checks"] if c["capability"]["outcome"] == "pass"][:count]:
        check["capability"] = {"outcome": outcome}
    return replace(entry, result=result)


def test_a_layer_with_fewer_scenarios_is_not_compared() -> None:
    # Without OBI, L1 and L2 tie.
    entries = [e for e in _subject("pydantic-ai-python") if e.layer != "OBI"]
    # L2 measured on chat.basic only: L1 wins, whatever L2 scores there.
    fewer = [e for e in entries if e.layer != "L2" or e.scenario[0] == "chat.basic"]
    found = verdict(fewer)
    assert found is not None
    assert (found.winner.layer, found.not_compared) == ("L1", ("L2",))
    assert found.runner_up is not None
    assert found.runner_up.layer == "L3-auto"
    page = render(fewer, {"pydantic-ai-python": load_subject("pydantic-ai-python")})
    text = page["subjects/pydantic-ai-python/index.html"].decode("utf-8")
    assert 'Not compared, because not measured on every scenario: <a href="L2.html">' in text


def test_capability_then_conformance_then_preference() -> None:
    # Without OBI, L1 and L2 tie.
    entries = [e for e in _subject("pydantic-ai-python") if e.layer != "OBI"]
    # One capability flaky at L1: L2 wins on capability; flaky does not count.
    flaky = [_with_capability(e, "flaky", 1) if e.layer == "L1" else e for e in entries]
    found = verdict(flaky)
    assert found is not None
    assert (found.winner.layer, found.decided_by) == ("L2", "capability")

    # One conformance pass less at L1: L2 wins on conformance.
    def less_conformance(entry: Entry) -> Entry:
        result = copy.deepcopy(entry.result)
        check = next(
            c
            for c in result["checks"]
            if c["conformance"] and c["conformance"]["outcome"] == "pass"
        )
        check["conformance"] = {"outcome": "missing"}
        return replace(entry, result=result)

    fewer = [
        less_conformance(e) if (e.layer, e.scenario[0]) == ("L1", "chat.basic") else e
        for e in entries
    ]
    found = verdict(fewer)
    assert found is not None
    assert (found.winner.layer, found.decided_by) == ("L2", "conformance")


def test_no_verdict_without_a_capability_pass() -> None:
    # Setups that record nothing still pass the duplicate checks: fail every pass instead.
    entries = [
        _with_capability(e, "fail", len(e.result["checks"]))
        for e in _subject("openai-python")
        if e.layer in ("L0", "L1")
    ]
    assert verdict(entries) is None
    pages = render(entries, {"openai-python": load_subject("openai-python")})
    subject = pages["subjects/openai-python/index.html"].decode("utf-8")
    assert '<p class="lead">No telemetry measured in any setup.</p>' in subject
    # An empty ring, without a number.
    assert "<text" not in subject.split('class="hero', 1)[1].split("</section>", 1)[0]


def test_pre_release_versions() -> None:
    for version in ("1.3b0", "0.67b1", "2.0rc1", "1.0.dev3", "1.0a1", "1.0.0-beta.1", "3.0c2"):
        assert is_pre_release(version), version
    for version in ("2.79.0", "6.2.0", "1.0.post1", "1.0+abc", "2024.12.1"):
        assert not is_pre_release(version), version


def test_the_verdict_is_on_the_pages() -> None:
    pages = build(RESULTS)
    openai = pages["subjects/openai-python/index.html"].decode("utf-8")
    # L0 records nothing; it passes the duplicate checks that need no telemetry.
    assert (
        "Out of the box you get <b>11</b>. With OpenTelemetry instrumentation you get to "
        '<span class="hl">100</span>.'
    ) in openai
    assert "Misses 19 checks that the best setup passes: call span is a client span," in openai
    assert "Telemetry only" in openai
    assert '<span class="chip">pre-release</span>' in openai
    assert "<b>Pre-release.</b>" in openai
    assert 'href="layers.html#verdict-method"' in openai
    anthropic = pages["subjects/anthropic-node/index.html"].decode("utf-8")
    assert (
        "Out of the box you get <b>73</b>. With eBPF instrumentation (OBI) you get to "
        '<span class="hl">83</span>.'
    ) in anthropic
    assert "Without a sidecar: built in, 73" in anthropic
    assert "<b>Linux only, privileged.</b>" in anthropic
    assert "Misses 5 checks that the best setup passes" in anthropic
    assert "Passes 3 the best setup misses: calls and tools run under one agent span," in anthropic
    gemini = pages["subjects/gemini-python/index.html"].decode("utf-8")
    assert "Without a sidecar: OpenTelemetry zero-code bundle, 14" in gemini


# --- determinism ----------------------------------------------------------------------------


def test_building_twice_gives_identical_bytes(tmp_path: Path) -> None:
    write(build(RESULTS), tmp_path / "one")
    write(build(copy_results(tmp_path / "elsewhere")), tmp_path / "two")
    files = [
        {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        for d in (tmp_path / "one", tmp_path / "two")
    ]
    assert files[0] == files[1]
    entries = load_results(RESULTS)
    subjects = {e.subject_id for e in entries}
    layers = {(e.subject_id, e.layer) for e in entries}
    # The marker, the start page, the agent files (instrument.md, llms.txt, the index and the
    # schemas), the assets, and per subject its page, its setups compared, its document and one
    # page per setup.
    agent_files = 3 + len(SCHEMA_FILES)
    expected = 1 + 1 + agent_files + len(ASSETS) + 3 * len(subjects) + len(layers)
    assert len(files[0]) == expected


# --- writing and the CLI --------------------------------------------------------------------


def test_cli_builds_the_site(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "site"
    argv = ["--results", str(RESULTS), "--out", str(out), "--base-url", "https://example.org"]
    assert cli.main(argv) == 0
    assert capsys.readouterr().out.strip() == str((out / "index.html").resolve())
    assert (out / MARKER).is_file()
    assert (out / "subjects" / "openai-python" / "index.html").is_file()
    assert (out / "subjects" / "openai-python" / "L3.html").is_file()
    assert "https://example.org/<wbr>instrument.md" in (out / "index.html").read_text("utf-8")


def test_a_rebuild_replaces_the_earlier_build(tmp_path: Path) -> None:
    out = tmp_path / "site"
    write({"index.html": b"old", "subjects/gone.html": b"old"}, out)
    write(build(RESULTS), out)
    assert not (out / "subjects" / "gone.html").exists()
    assert (out / "index.html").read_bytes() != b"old"


def test_other_directories_are_not_replaced(tmp_path: Path) -> None:
    out = tmp_path / "site"
    out.mkdir()
    (out / "notes.txt").write_text("mine\n", encoding="utf-8")
    with pytest.raises(SiteError, match="not replacing"):
        write(build(RESULTS), out)
    assert (out / "notes.txt").is_file()


def test_cli_reports_an_invalid_results_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--results", str(tmp_path / "none"), "--out", str(tmp_path / "site")]) == 1
    assert "no results directory" in capsys.readouterr().err
    assert not (tmp_path / "site").exists()


def test_cli_reports_a_subject_missing_from_the_catalogue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "site"
    argv = ["--results", str(RESULTS), "--out", str(out), "--catalogue", str(tmp_path)]
    assert cli.main(argv) == 1
    assert "no subject" in capsys.readouterr().err
    assert not out.exists()
