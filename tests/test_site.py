"""The static site (ADR-0014): golden pages, escaping, determinism and the CLI."""

import copy
import os
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

import pytest

from canitrace.results import Entry, load_results
from canitrace.site import MARKER, SiteError, build, write
from canitrace.site import __main__ as cli
from canitrace.site.pages import headline, render, score, score_class
from canitrace.site.verdict import LAYER_PREFERENCE, is_pre_release, verdict
from tests.results_helpers import HOSTILE, HOSTILE_ESCAPED, REPO, RESULTS, copy_results, showcase

GOLDEN = REPO / "tests" / "fixtures" / "golden" / "site"


def _check_golden(name: str, pages: dict[str, bytes]) -> None:
    directory = GOLDEN / name
    if os.environ.get("CANITRACE_UPDATE_GOLDEN") == "1":
        for path, data in pages.items():
            (directory / path).parent.mkdir(parents=True, exist_ok=True)
            (directory / path).write_bytes(data)
    found = sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*.html"))
    assert found == sorted(pages), "rerun with CANITRACE_UPDATE_GOLDEN=1"
    for path, data in pages.items():
        assert (directory / path).read_bytes() == data, "rerun with CANITRACE_UPDATE_GOLDEN=1"


def test_golden_pages_of_the_committed_results() -> None:
    _check_golden("committed", build(RESULTS))


def test_golden_pages_of_every_outcome(tmp_path: Path) -> None:
    _check_golden("showcase", build(showcase(tmp_path / "results")))


# --- escaping and what the pages may contain ------------------------------------------------


class _Collect(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: set[str] = set()
        self.attributes: set[str] = set()
        self.links: list[str] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.add(tag)
        for name, value in attrs:
            self.attributes.add(name)
            if name in ("href", "src", "action"):
                self.links.append(value or "")

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def _parse(data: bytes) -> _Collect:
    parser = _Collect()
    parser.feed(data.decode("utf-8"))
    parser.close()
    return parser


def test_untrusted_text_renders_inert(tmp_path: Path) -> None:
    pages = build(showcase(tmp_path / "results"))
    subject = pages["subjects/example-sdk.html"].decode("utf-8")
    assert HOSTILE_ESCAPED in subject  # the observed note and the layer setting
    for path, data in pages.items():
        text = data.decode("utf-8")
        assert "<script" not in text.lower(), path
        assert "<b>" not in text, path
        parsed = _parse(data)
        assert "script" not in parsed.tags
        assert not {a for a in parsed.attributes if a.startswith("on")}
    # Escaped, the note still reads as the text that was observed.
    assert HOSTILE in "".join(_parse(pages["subjects/example-sdk.html"]).text)


def test_pages_fetch_nothing_and_link_only_within_the_site() -> None:
    pages = build(RESULTS)
    for path, data in pages.items():
        parsed = _parse(data)
        assert {"script", "link", "img", "iframe", "object"}.isdisjoint(parsed.tags), path
        assert "src" not in parsed.attributes
        for link in parsed.links:
            assert "://" not in link, (path, link)
            assert not link.startswith("//"), (path, link)
            target = link.split("#", 1)[0]
            if target:
                resolved = (Path("/site") / path).parent.joinpath(target).resolve()
                assert resolved.relative_to("/site").as_posix() in pages, (path, link)


def test_every_anchor_link_has_a_target(tmp_path: Path) -> None:
    for pages in (build(RESULTS), build(showcase(tmp_path / "results"))):
        for path, data in pages.items():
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
            assert text.count("<table>") == text.count("<caption")


def test_tables_are_labelled_for_assistive_technology() -> None:
    for data in build(RESULTS).values():
        text = data.decode("utf-8")
        assert '<html lang="en">' in text
        assert 'name="viewport"' in text
        assert "<th>" not in text, "every header cell has a scope"


# --- what the pages say ---------------------------------------------------------------------


def test_headline_counts_are_computed_from_the_outcomes() -> None:
    by_place = {(e.subject_id, e.layer, e.scenario[0]): e.result for e in load_results(RESULTS)}
    openai_l3 = by_place[("openai-python", "L3", "chat.basic")]
    assert headline(openai_l3) == "13/13 capability, 12/12 conformance"
    openai_l0 = by_place[("openai-python", "L0", "chat.error")]
    assert headline(openai_l0) == "0/9 capability, 0/8 conformance"
    langchain_l1 = by_place[("langchain-python", "L1", "chat.basic")]
    assert headline(langchain_l1) == "5/13 capability, 4/12 conformance"
    langchain_l3 = by_place[("langchain-python", "L3", "chat.basic")]
    assert headline(langchain_l3) == "13/13 capability, 12/12 conformance"
    pydantic_ai_l1 = by_place[("pydantic-ai-python", "L1", "chat.basic")]
    assert headline(pydantic_ai_l1) == "12/13 capability, 11/12 conformance"


def test_not_applicable_is_not_scored(tmp_path: Path) -> None:
    (entry,) = load_results(showcase(tmp_path / "results"))
    # 13 checks, one not applicable; 12 with a conformance axis, one not applicable.
    assert headline(entry.result) == "9/12 capability, 8/11 conformance"


def test_footer_names_every_input(tmp_path: Path) -> None:
    entries = load_results(RESULTS)
    page = render(entries)["subjects/openai-python.html"].decode("utf-8")
    footer = page.split("<footer>", 1)[1]
    openai = [e for e in entries if e.subject_id == "openai-python"]
    for entry in openai:
        assert entry.result_sha256 in footer
        for evidence in entry.result["inputs"]["evidence"]:
            assert evidence in footer
        for manifest in entry.manifests:
            assert manifest["environment"]["image_digest"] in footer
            assert manifest["harness"]["commit"] in footer
            for package in manifest["layer"]["packages"]:
                assert package["name"] in footer
    assert openai[0].result["inputs"]["scorer"]["commit"] in footer


# --- the verdict (ADR-0020) ---------------------------------------------------------------


def _subject(subject: str) -> list[Entry]:
    return [e for e in load_results(RESULTS) if e.subject_id == subject]


def test_verdicts_of_the_committed_results() -> None:
    found = {s: verdict(_subject(s)) for s in sorted({e.subject_id for e in load_results(RESULTS)})}
    summary = {
        s: (v.winner.layer, v.decided_by, v.runner_up and v.runner_up.layer, bool(v.pre_release))
        for s, v in found.items()
        if v is not None
    }
    assert summary == {
        "anthropic-node": ("OBI", "capability", "L0", False),
        "anthropic-python": ("L3", "capability", "OBI", True),
        "azure-openai-python": ("L3", "capability", "L0", True),
        "bedrock-node": ("L3", "preference", "L3-auto", False),
        "bedrock-python": ("L3", "conformance", "L3-auto", True),
        "gemini-python": ("OBI", "capability", "L0", False),
        "langchain-python": ("L3", "preference", "OBI", True),
        "openai-python": ("L3", "preference", "OBI", True),
        "vercel-ai-node": ("OBI", "capability", "L2", False),
        "pydantic-ai-python": ("OBI", "capability", "L1", False),
    }
    pydantic_ai = found["pydantic-ai-python"]
    assert pydantic_ai is not None
    assert pydantic_ai.runner_up is not None
    # OBI passes every check; L1 misses operation.duration and error.type.
    assert (pydantic_ai.winner.capability, pydantic_ai.winner.conformance) == (36, 33)
    assert (pydantic_ai.runner_up.capability, pydantic_ai.runner_up.conformance) == (32, 29)
    assert not pydantic_ai.native
    openai = found["openai-python"]
    assert openai is not None
    assert (openai.winner.capability, openai.winner.capability_of) == (36, 36)
    assert (openai.winner.conformance, openai.winner.conformance_of) == (33, 33)
    # L3 and OBI tie on both axes; OpenTelemetry's package comes before OBI.
    assert openai.runner_up is not None
    assert (openai.runner_up.capability, openai.runner_up.conformance) == (36, 33)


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
    # Without OBI, which passes every check here, L1 and L2 tie.
    entries = [e for e in _subject("pydantic-ai-python") if e.layer != "OBI"]
    # L2 measured on chat.basic only: L1 wins, whatever L2 scores there.
    fewer = [e for e in entries if e.layer != "L2" or e.scenario[0] == "chat.basic"]
    found = verdict(fewer)
    assert found is not None
    assert (found.winner.layer, found.not_compared) == ("L1", ("L2",))
    assert found.runner_up is not None
    assert found.runner_up.layer == "L0"


def test_capability_then_conformance_then_preference() -> None:
    # Without OBI, which passes every check here, L1 and L2 tie.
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
    entries = [e for e in _subject("openai-python") if e.layer in ("L0", "L1")]
    assert verdict(entries) is None
    assert "No verdict" in render(entries)["subjects/openai-python.html"].decode("utf-8")


def test_pre_release_versions() -> None:
    for version in ("1.3b0", "0.67b1", "2.0rc1", "1.0.dev3", "1.0a1", "1.0.0-beta.1", "3.0c2"):
        assert is_pre_release(version), version
    for version in ("2.79.0", "6.2.0", "1.0.post1", "1.0+abc", "2024.12.1"):
        assert not is_pre_release(version), version


def test_the_verdict_is_on_the_pages() -> None:
    pages = build(RESULTS)
    subject = pages["subjects/openai-python.html"].decode("utf-8")
    assert "Tied with OBI on capability and conformance passes; decided by layer" in subject
    assert "Telemetry only" in subject
    assert 'href="#verdict-method"' in subject
    openai = pages["subjects/openai-python.html"].decode("utf-8")
    assert "<strong>Pre-release.</strong>" in openai
    index = pages["index.html"].decode("utf-8")
    assert 'href="subjects/openai-python.html#verdict"' in index


# --- determinism ----------------------------------------------------------------------------


def test_building_twice_gives_identical_bytes(tmp_path: Path) -> None:
    write(build(RESULTS), tmp_path / "one")
    write(build(copy_results(tmp_path / "elsewhere")), tmp_path / "two")
    files = [
        {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        for d in (tmp_path / "one", tmp_path / "two")
    ]
    assert files[0] == files[1]
    subjects = {e.subject_id for e in load_results(RESULTS)}
    assert len(files[0]) == 2 + len(subjects), "index, build marker and one page per subject"


# --- writing and the CLI --------------------------------------------------------------------


def test_cli_builds_the_site(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "site"
    assert cli.main(["--results", str(RESULTS), "--out", str(out)]) == 0
    assert capsys.readouterr().out.strip() == str((out / "index.html").resolve())
    assert (out / MARKER).is_file()
    assert (out / "subjects" / "openai-python.html").is_file()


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


def test_score_class_grades_by_ratio() -> None:
    assert score_class(0, 12) == "sc-0"
    assert score_class(12, 12) == "sc-10"
    assert score_class(0, 0) == "sc-none"
    assert score_class(1, 100) == "sc-1"
    assert score_class(99, 100) == "sc-9"
    assert score_class(6, 12) == "sc-5"
    ranks = [int(score_class(n, 13).removeprefix("sc-")) for n in range(14)]
    assert ranks == sorted(ranks)


def test_score_keeps_the_numbers_as_text_with_a_reading() -> None:
    html_ = score(8, 13, "capability")
    assert ">8/13<" in html_
    assert 'title="8 of 13 capability checks pass"' in html_
    assert "sc-none" in score(0, 0)
