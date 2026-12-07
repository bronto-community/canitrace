from pathlib import Path

import pytest

from tools.check_denylist import compile_terms, find_hits, load_terms, main


def test_load_terms_skips_comments_and_blanks(tmp_path: Path) -> None:
    f = tmp_path / "list.txt"
    f.write_text("# comment\n\nAcme Corp\n  Globex  \n", encoding="utf-8")
    assert load_terms(f) == ["Acme Corp", "Globex"]


def test_matches_whole_words_case_insensitively(tmp_path: Path) -> None:
    pattern = compile_terms(["Acme"])
    assert pattern is not None
    doc = tmp_path / "doc.md"
    doc.write_text("ok\nwe met ACME today\nacmes and pacme do not count\n", encoding="utf-8")
    assert find_hits(pattern, [doc]) == [(doc, 2)]


def test_empty_list_compiles_to_none() -> None:
    assert compile_terms([]) is None


def test_hit_fails_without_printing_the_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deny = tmp_path / "deny.txt"
    deny.write_text("Initech\n", encoding="utf-8")
    doc = tmp_path / "doc.md"
    doc.write_text("a call with Initech\n", encoding="utf-8")
    monkeypatch.setenv("CANITRACE_DENYLIST", str(deny))
    assert main([str(doc)]) == 1
    err = capsys.readouterr().err
    assert f"{doc}:1" in err
    assert "Initech" not in err


def test_missing_list_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CANITRACE_DENYLIST", str(tmp_path / "absent.txt"))
    assert main([]) == 0
