"""The api/v1 contract (ADR-0034): every published property is classified public or internal,
and the text for agents names only public ones. Staleness (ADR-0035): the documents carry the
date, the pages are marked against the build's as-of date."""

import json
import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from canitrace.documents import load_schema
from canitrace.site import SiteError, build
from canitrace.site import __main__ as cli
from canitrace.site.agents import AVOID, INDEX_PATH, SCHEMA_FILES
from canitrace.site.fresh import STALE_DAYS, check_as_of, is_stale, stale_after
from tests.results_helpers import REPO, RESULTS

Doc = dict[str, Any]
KINDS = ("recipe", "recipe-index")
CONTRACT = "x-contract"
LEVELS = ("public", "internal")
CONDITIONS = ("if", "then", "else", "not")
"""Keywords whose subschemas constrain declared properties rather than declare new ones."""
MOCKUP = REPO / "docs" / "design" / "site-mockup"
STALE = "<b>Stale.</b>"
FILE = re.compile(r"\.(json|md|txt|py|mjs|lock|toml|cfg|yaml)$")
"""File names, which look like field paths."""


def _declared(node: object, where: str = "") -> Iterator[tuple[str, Doc]]:
    """Every property declaration in a schema, with its path, outside conditions."""
    if isinstance(node, list):
        for item in cast(list[object], node):
            yield from _declared(item, where)
        return
    if not isinstance(node, dict):
        return
    for key, value in cast(Doc, node).items():
        if key in CONDITIONS:
            continue
        if key == "properties" and isinstance(value, dict):
            for name, sub in cast(Doc, value).items():
                yield f"{where}.{name}", cast(Doc, sub)
                yield from _declared(sub, f"{where}.{name}")
        elif key == "$defs" and isinstance(value, dict):
            for name, sub in cast(Doc, value).items():
                yield from _declared(sub, f"#{name}")
        else:
            yield from _declared(value, where)


def _resolve(schema: Doc, node: Doc) -> Doc:
    ref = node.get("$ref")
    if not isinstance(ref, str):
        return node
    target: Any = schema
    for part in ref.removeprefix("#/").split("/"):
        target = target[part]
    return cast(Doc, target)


def _under(schema: Doc, node: object, level: str, where: str) -> Iterator[tuple[str, str, str]]:
    """(path, own level, inherited level) of each property reached from ``node``, through
    references, so that a definition used under an internal property is checked there."""
    if isinstance(node, list):
        for item in cast(list[object], node):
            yield from _under(schema, item, level, where)
        return
    if not isinstance(node, dict):
        return
    node = cast(Doc, node)
    if "$ref" in node:
        yield from _under(schema, _resolve(schema, node), level, where)
    for key, value in node.items():
        if key in CONDITIONS or key == "$defs":
            continue
        if key == "properties" and isinstance(value, dict):
            for name, sub in cast(Doc, value).items():
                own = cast(Doc, sub).get(CONTRACT, "")
                yield f"{where}.{name}", own, level
                yield from _under(schema, sub, "internal" if level == "internal" else own, name)
        else:
            yield from _under(schema, value, level, where)


def _public_names() -> set[str]:
    return {
        path.rsplit(".", 1)[1]
        for kind in KINDS
        for path, sub in _declared(load_schema(kind, 1))
        if sub.get(CONTRACT) == "public"
    }


@pytest.fixture(scope="module")
def site() -> dict[str, bytes]:
    return build(RESULTS)


# --- the contract ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_every_published_property_is_classified(kind: str) -> None:
    declared = list(_declared(load_schema(kind, 1)))
    assert len(declared) > 20
    unclassified = [path for path, sub in declared if sub.get(CONTRACT) not in LEVELS]
    assert unclassified == []


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_public_hides_under_an_internal_property(kind: str) -> None:
    schema = load_schema(kind, 1)
    found = list(_under(schema, schema, "public", ""))
    assert found
    assert [path for path, own, above in found if above == "internal" and own == "public"] == []


def test_what_is_internal() -> None:
    """The list ADR-0034 gives: provenance inside the repository, how the verdict was reached,
    and what the prompt eval uses. A change here is a change of the ADR."""
    internal = {
        path
        for kind in KINDS
        for path, sub in _declared(load_schema(kind, 1))
        if sub.get(CONTRACT) == "internal"
    }
    assert internal == {
        ".verdict.decided_by",
        ".verdict.runner_up",
        ".verdict.not_compared",
        "#layer_summary.lost_on",
        "#layer_summary.lacks",
        "#source.path",
        "#source.sha256",
        "#bootstrap.source",
        "#recipe.install.lock",
        "#recipe.install.lock.format",
        "#recipe.install.lock.path",
        "#recipe.install.lock.sha256",
        "#recipe.expect.content.off_loses",
        "#recipe.expect.content.off_loses.check",
        "#recipe.expect.content.off_loses.title",
        "#recipe.expect.content.off_loses.passes",
    }
    assert all(
        sub.get(CONTRACT) == "public" for _, sub in _declared(load_schema("recipe-index", 1))
    )


def _named_fields(text: str) -> set[str]:
    """The field names text for agents names in code spans of dotted paths, as
    ``test_instrument_md_names_only_fields_of_version_1`` reads them."""
    names = {p.rsplit(".", 1)[1] for k in KINDS for p, _ in _declared(load_schema(k, 1))}
    return {
        part
        for code in re.findall(r"`([a-z_][a-z0-9_.\[\]]*)(?::[^`]*)?`", text)
        if "." in code and code.split(".", 1)[0] in names | {AVOID} and not FILE.search(code)
        for part in re.sub(r"\[[0-9]+\]", "", code).split(".")
    } | {code for code in re.findall(r"`([a-z_][a-z0-9_]*)`", text) if code in names}


@pytest.mark.parametrize("name", ["instrument.md", "llms.txt"])
def test_text_for_agents_names_only_public_fields(site: dict[str, bytes], name: str) -> None:
    named = _named_fields(site[name].decode("utf-8"))
    assert len(named) > 5
    assert sorted(named - _public_names() - {AVOID}) == []


@pytest.mark.parametrize(("path", "packaged"), sorted(SCHEMA_FILES.items()))
def test_the_mockup_carries_the_packaged_schemas(path: str, packaged: str) -> None:
    published = (MOCKUP / path).read_bytes()
    assert published == (REPO / "src" / "canitrace" / "schemas" / packaged).read_bytes()


def test_llms_txt_states_the_promise(site: dict[str, bytes]) -> None:
    text = site["llms.txt"].decode("utf-8")
    for promise in ("`x-contract`", "`internal`", "api/v2/"):
        assert promise in text


# --- staleness ------------------------------------------------------------------------------


def test_the_rule() -> None:
    assert STALE_DAYS == 90
    assert stale_after("2026-12-18") == "2027-03-18"
    assert not is_stale("2026-12-18", "2027-03-18")
    assert is_stale("2026-12-18", "2027-03-19")
    assert not is_stale("2026-12-18", "2026-12-01")
    assert check_as_of("2027-01-02") == "2027-01-02"
    for bad in ("2027-1-2", "20270102", "2027-02-30", "today"):
        with pytest.raises(ValueError, match="YYYY-MM-DD"):
            check_as_of(bad)


def _documents(files: dict[str, bytes]) -> dict[str, Doc]:
    prefix = "api/v1/subjects/"
    return {p: cast(Doc, json.loads(b)) for p, b in files.items() if p.startswith(prefix)}


def test_documents_and_index_carry_stale_after(site: dict[str, bytes]) -> None:
    documents = _documents(site)
    assert documents
    for doc in documents.values():
        start = date.fromisoformat(doc["measured"]["from"])
        assert doc["stale_after"] == (start + timedelta(days=STALE_DAYS)).isoformat()
    by_id = {d["subject"]["id"]: d for d in documents.values()}
    index = json.loads(site[INDEX_PATH])
    for names in index["packages"].values():
        for entries in names.values():
            for entry in entries:
                assert entry["stale_after"] == by_id[entry["subject"]]["stale_after"]
    text = site["llms.txt"].decode("utf-8")
    for doc in documents.values():
        assert f"stale after {doc['stale_after']}" in text
    assert "`stale_after`" in site["instrument.md"].decode("utf-8")


def test_pages_are_marked_against_as_of_and_documents_never_are(site: dict[str, bytes]) -> None:
    documents = _documents(site)
    latest = max(d["stale_after"] for d in documents.values())
    late = (date.fromisoformat(latest) + timedelta(days=1)).isoformat()
    marked = build(RESULTS, as_of=late)
    pages = [p for p in site if re.fullmatch(r"subjects/[^/]+/index\.html", p)]
    assert len(pages) == len(documents)
    for page in pages:
        assert STALE not in site[page].decode("utf-8"), "the committed results are current"
        assert STALE in marked[page].decode("utf-8"), page
        assert "current until" in site[page].decode("utf-8")
    changed = {p for p in site if site[p] != marked[p]}
    assert changed == set(pages), "only the subject pages depend on the as-of date"


def test_a_bad_as_of_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SiteError):
        build(RESULTS, as_of="2027-13-01")
    out = tmp_path / "site"
    assert cli.main(["--results", str(RESULTS), "--out", str(out), "--as-of", "soon"]) == 1
    assert "as-of" in capsys.readouterr().err
    assert not out.exists()
