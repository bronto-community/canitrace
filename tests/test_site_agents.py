"""Files for coding agents (ADR-0027, Phase 5): api/v1 against its schemas and the golden
recipes, lookup and the version rule, links, and the fields instrument.md names."""

import json
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, cast

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from canitrace.catalogue import CATALOGUE_DIR, CatalogueError, load_subject
from canitrace.documents import load_schema, validate
from canitrace.site import build
from canitrace.site.agents import (
    AVOID,
    INDEX_PATH,
    SCHEMA_FILES,
    fit,
    md,
    schema_bytes,
    subject_path,
)
from canitrace.site.start import prompt
from tests.results_helpers import HOSTILE, REPO, RESULTS

Doc = dict[str, Any]
BASE = "https://canitrace.example/docs"
RECIPES = REPO / "tests" / "fixtures" / "golden" / "recipes"
FILE = re.compile(r"\.(json|md|txt|py|mjs|lock|toml|cfg|yaml)$")
"""File names in instrument.md, which look like field paths."""


@pytest.fixture(scope="module")
def site() -> dict[str, bytes]:
    return build(RESULTS, base_url=BASE)


@pytest.fixture(scope="module")
def plain() -> dict[str, bytes]:
    return build(RESULTS)


def _json(files: dict[str, bytes], path: str) -> Doc:
    return cast(Doc, json.loads(files[path]))


def _documents(files: dict[str, bytes]) -> dict[str, Doc]:
    prefix, suffix = "api/v1/subjects/", ".json"
    return {
        p.removeprefix(prefix).removesuffix(suffix): _json(files, p)
        for p in files
        if p.startswith(prefix)
    }


def _entries(index: Doc) -> list[tuple[str, str, Doc]]:
    return [
        (ecosystem, name, entry)
        for ecosystem, names in index["packages"].items()
        for name, entries in names.items()
        for entry in entries
    ]


# --- the files and their schemas ------------------------------------------------------------


def test_every_api_file_fits_its_schema(site: dict[str, bytes]) -> None:
    assert validate(_json(site, INDEX_PATH)) == "recipe-index"
    documents = _documents(site)
    assert sorted(documents) == sorted(p.name for p in RESULTS.iterdir() if p.is_dir())
    for document in documents.values():
        assert validate(document) == "recipe"
    for path, name in SCHEMA_FILES.items():
        assert site[path] == schema_bytes(name)
        assert json.loads(site[path])["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_subject_documents_are_the_golden_recipes(plain: dict[str, bytes]) -> None:
    """The page and the API are built from one document; the golden recipes pin it."""
    for subject, _ in _documents(plain).items():
        assert plain[subject_path(subject)] == (RECIPES / f"{subject}.json").read_bytes(), subject


def test_documents_carry_the_evidence_url_they_were_built_with() -> None:
    url = "https://github.com/OWNER/NAME/releases/download"
    files = build(RESULTS, url)
    for document in _documents(files).values():
        assert document["links"]["evidence_base"] == url


def test_the_schemas_stay_drafts_until_the_site_is_published() -> None:
    # ADR-0027: drafts until the site is first published publicly, then frozen (ADR-0009).
    frozen = (REPO / "src" / "canitrace" / "schemas" / "FROZEN").read_text("utf-8")
    for kind in ("recipe", "recipe-index"):
        assert "(DRAFT)" in load_schema(kind, 1)["title"]
        assert f"{kind}.v1.json" not in frozen


# --- the index ------------------------------------------------------------------------------


def test_the_index_is_derived_from_the_subject_documents(site: dict[str, bytes]) -> None:
    index = _json(site, INDEX_PATH)
    documents = _documents(site)
    listed = {(e, n, entry["subject"]) for e, n, entry in _entries(index)}
    expected = {
        (d["subject"]["package"]["ecosystem"], name, subject)
        for subject, d in documents.items()
        for name in d["subject"]["lookup"]["names"]
    }
    assert listed == expected
    for _, _, entry in _entries(index):
        document = documents[entry["subject"]]
        assert entry["family"] == document["subject"]["family"]
        assert entry["measured_version"] == document["subject"]["package"]["version"]
        assert entry["range"] == document["subject"]["lookup"]["range"]
        assert entry["hint"] == document["subject"]["lookup"]["hint"]
        if document["recipes"]:
            assert entry["recommended"] == document["recipes"][0]["layer"]
            assert entry["runs"] == document["recipes"][0]["runs"]
        assert entry["percent"] == document["score"]["recommended"]["percent"]
    assert index["rubric"] == "2"


def test_lookup_hint_and_also_from_the_catalogue(site: dict[str, bytes]) -> None:
    packages = _json(site, INDEX_PATH)["packages"]
    openai = {e["subject"]: e for e in packages["pypi"]["openai"]}
    assert sorted(openai) == ["azure-openai-python", "openai-python"]
    assert all(e["hint"] for e in openai.values()), "one package, two subjects: hints decide"
    assert "Azure" in openai["azure-openai-python"]["hint"]
    assert [e["subject"] for e in packages["npm"]["openai"]] == ["openai-node"]
    # lookup.also: the full install leads to the measured slim package.
    assert packages["pypi"]["pydantic-ai"] == packages["pypi"]["pydantic-ai-slim"]
    # A framework names the provider SDK it calls as an app package (instrument.md, step 2).
    langchain = _documents(site)["langchain-python"]
    assert packages["pypi"]["langchain"][0]["family"]["kind"] == "framework"
    apps = {p["name"] for p in langchain["recipes"][0]["install"]["packages"] if p["role"] == "app"}
    assert "openai" in apps


def test_lookup_also_is_checked(tmp_path: Path) -> None:
    root = tmp_path / "subjects"
    shutil.copytree(CATALOGUE_DIR, root)
    toml = root / "pydantic-ai-python" / "subject.toml"
    original = toml.read_text("utf-8")
    assert load_subject("pydantic-ai-python", root).lookup_also == ("pydantic-ai",)
    for also, problem in [
        ('["pydantic_ai"]', "not written as pypi normalises it"),
        ('["pydantic-ai-slim"]', "the subject's own package"),
        ('["pydantic-ai", "pydantic-ai"]', "listed twice"),
    ]:
        toml.write_text(original.replace('also = ["pydantic-ai"]', f"also = {also}"), "utf-8")
        with pytest.raises(CatalogueError, match=problem):
            load_subject("pydantic-ai-python", root)


# --- the version rule -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("measured", "basis", "version", "expected"),
    [
        ("2.18.0", "same-major", "2.18.0", "measured"),
        ("2.18.0", "same-major", "2.18", "measured"),
        ("2.18.0", "same-major", "2.18.1", "assumed"),
        ("2.18.0", "same-major", "2.99.0", "assumed"),
        ("2.18.0", "same-major", "2.18.0.post1", "assumed"),
        ("2.18.0", "same-major", "3.0.0", "outside"),
        ("2.18.0", "same-major", "2.17.9", "outside"),
        ("2.18.0", "same-major", "1.99.0", "outside"),
        ("2.18.0", "same-major", "2.19.0rc1", "outside"),
        ("2.18.0", "same-major", "3.0.0b1", "outside"),
        ("0.67.1", "same-minor", "0.67.2", "assumed"),
        ("0.67.1", "same-minor", "0.68.0", "outside"),
        ("0.67b1", "same-minor", "0.67b1", "measured"),
        ("0.67b1", "same-minor", "0.67.0", "assumed"),
        ("0.67b1", "same-minor", "0.67b2", "outside"),
        ("1.18.0", "same-major", "1.18.0", "measured"),
        ("1.18.0", "same-major", "1.20.3", "assumed"),
        ("1.18.0", "same-major", "1.19.0-beta.1", "outside"),
        ("3.1188.0", "same-major", "3.1200.0", "assumed"),
        ("3.1188.0", "same-major", "4.0.0", "outside"),
    ],
)
def test_fit(measured: str, basis: str, version: str, expected: str) -> None:
    assert fit({"measured_version": measured, "basis": basis}, version) == expected


def test_emitted_ranges_follow_the_rule(site: dict[str, bytes]) -> None:
    """PyPI ranges are PEP 440 specifiers that hold exactly the releases fit calls measured or
    assumed; npm and Maven ranges have the one shape their ecosystem writes (Maven's is a
    version range, measured inclusive, upper bound exclusive)."""
    for ecosystem, _, entry in _entries(_json(site, INDEX_PATH)):
        measured = entry["measured_version"]
        major, minor = (int(n) for n in measured.split(".")[:2])
        assert entry["basis"] == ("same-minor" if major == 0 else "same-major")
        upper = f"{major}.{minor + 1}" if major == 0 else f"{major + 1}"
        if ecosystem == "npm":
            assert entry["range"] == f">={measured} <{upper}.0" + ("" if major == 0 else ".0")
            continue
        if ecosystem == "maven":
            assert entry["range"] == f"[{measured},{upper})"
            continue
        specifier = SpecifierSet(entry["range"])
        candidates = [measured, f"{major}.{minor}.99", f"{major}.{minor + 1}.0", f"{major + 1}.0"]
        candidates += [f"{major}.{max(minor - 1, 0)}.0", f"{upper}.0", f"{major}.99.0"]
        for version in candidates:
            inside = Version(version) in specifier
            assert inside == (fit(entry, version) != "outside"), (entry["subject"], version)


# --- links ----------------------------------------------------------------------------------


def _resolves(files: dict[str, bytes], base: str, link: str) -> bool:
    path = PurePosixPath(base).parent.joinpath(link).as_posix() if base else link
    parts: list[str] = []
    for part in path.split("/"):
        if part == "..":
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    target = "/".join(parts)
    return target in files or f"{target}/index.html" in files


def test_every_link_in_the_json_resolves_inside_the_site(site: dict[str, bytes]) -> None:
    index = _json(site, INDEX_PATH)
    for _, _, entry in _entries(index):
        assert _resolves(site, INDEX_PATH, entry["href"]), entry["href"]
    for document in _documents(site).values():
        links = document["links"]
        assert _resolves(site, "", links["page"]), links["page"]
        assert _resolves(site, "", links["layers"]), links["layers"]
        for row in document["layers"]:
            assert _resolves(site, "", row["page"]), row["page"]
        for recipe in document["recipes"]:
            # Repository paths name what was measured; the digests pin them.
            assert (REPO / recipe["install"]["lock"]["path"]).is_file()
            if recipe["bootstrap"]["needed"]:
                assert (REPO / recipe["bootstrap"]["source"]["path"]).is_file()


@pytest.mark.parametrize("base", [BASE, None])
def test_text_files_link_only_within_the_site(base: str | None) -> None:
    files = build(RESULTS, base_url=base)
    root = f"{base}/" if base else ""
    llms = files["llms.txt"].decode("utf-8")
    links = re.findall(r"\]\(([^)]+)\)", llms)
    assert len(links) > 10
    for link in links:
        assert link.startswith(root), link
        assert "://" not in link.removeprefix(root), link
        assert _resolves(files, "", link.removeprefix(root)), link
    instrument = files["instrument.md"].decode("utf-8")
    if base:
        named = re.findall(re.escape(root) + r"([A-Za-z0-9_./<>-]*)", instrument)
        assert {"api/v1/index.json", "llms.txt"} <= set(named)
        for path in named:
            path = path.rstrip(".").replace("<subject>", "openai-python")
            assert path in ("", "api/v1/") or _resolves(files, "", path), path
    else:
        assert "://" not in instrument
    # The prompt on the start page points at this file.
    assert prompt(base).endswith(f"{root}instrument.md")


def test_subject_pages_link_their_document(site: dict[str, bytes]) -> None:
    page = site["subjects/openai-python/index.html"].decode("utf-8")
    assert 'href="../../api/v1/subjects/openai-python.json"' in page


def test_catalogue_text_is_inert_in_markdown() -> None:
    escaped = md(HOSTILE + " [x](javascript:y)")
    assert re.search(r"(?<!\\)[<>\[\]`]", escaped) is None


# --- instrument.md names the fields of format version 1 -------------------------------------


def _property_names(schema: object) -> set[str]:
    found: set[str] = set()
    if isinstance(schema, dict):
        node = cast(dict[str, object], schema)
        properties = node.get("properties")
        if isinstance(properties, dict):
            found |= set(cast(dict[str, object], properties))
        for value in node.values():
            found |= _property_names(value)
    elif isinstance(schema, list):
        for item in cast(list[object], schema):
            found |= _property_names(item)
    return found


def test_instrument_md_names_only_fields_of_version_1(site: dict[str, bytes]) -> None:
    text = site["instrument.md"].decode("utf-8")
    names = _property_names(load_schema("recipe", 1)) | _property_names(
        load_schema("recipe-index", 1)
    )
    # ADR-0031's avoid list is named before the data has it; once the schema gains it, the
    # exception goes away by itself.
    allowed = {AVOID} - names
    known = names | allowed
    fields = {
        part
        for code in re.findall(r"`([a-z_][a-z0-9_.\[\]]*)(?::[^`]*)?`", text)
        if "." in code and code.split(".", 1)[0] in known and not FILE.search(code)
        for part in re.sub(r"\[[0-9]+\]", "", code).split(".")
    }
    assert len(fields) > 10
    unknown = sorted(fields - known)
    assert unknown == [], unknown
    for field in ("measured_version", "range", "basis", "hint", "family", "recipes", "substitute"):
        assert f"`{field}" in text, field
    for field in ("install.packages", "bootstrap.content", "start.command", "expect.content"):
        assert field in text, field
    assert AVOID not in load_schema("recipe", 1)["$defs"]["recipe"]["properties"] or (
        f"`{AVOID}`" in text
    )


def test_instrument_md_keeps_its_rules() -> None:
    """The guards ADR-0030 measures, stated where an agent reads them."""
    text = build(RESULTS)["instrument.md"].decode("utf-8")
    for rule in (
        "Do not turn on recording of prompts and replies (message content) without asking.",
        "Do not write an endpoint, host, token or key into the repository.",
        "Do not add a second OpenTelemetry SDK set-up, a second exporter, or a second",
        "Do not add `app` packages",
        "Do not add it unless the user asks for it.",
        "the match is assumed, not measured",
        "`OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_SERVICE_NAME` are always the",
    ):
        assert rule in text, rule
    assert "{" not in text.replace("{entrypoint}", ""), "an unfilled placeholder"
