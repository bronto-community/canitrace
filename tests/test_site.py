"""The static site (ADR-0014): golden pages, escaping, determinism and the CLI."""

import os
from html.parser import HTMLParser
from pathlib import Path

import pytest

from canitrace.results import load_results
from canitrace.site import MARKER, SiteError, build, write
from canitrace.site import __main__ as cli
from canitrace.site.pages import headline, render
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
