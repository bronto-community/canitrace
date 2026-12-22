import gzip
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from canitrace.site.publish import ARCHIVE, PackError, main, pack, write


def _site(root: Path, order: tuple[str, ...] = ("index.json", "subjects/a.json")) -> Path:
    api = root / "api" / "v1"
    for name in order:
        path = api / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": "x/1", "name": name}) + "\n", encoding="utf-8")
    (root / "index.html").write_text("<html>", encoding="utf-8")
    return root


def _names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return tar.getnames()


def test_two_packs_give_the_same_bytes(tmp_path: Path) -> None:
    site = _site(tmp_path / "one", ("subjects/b.json", "index.json", "subjects/a.json"))
    first = pack(site)
    for path in site.rglob("*.json"):
        os.utime(path, (1_000_000, 1_000_000))
    assert pack(site) == first


def test_same_files_created_in_another_order_give_the_same_bytes(tmp_path: Path) -> None:
    one = _site(tmp_path / "one", ("subjects/b.json", "index.json", "subjects/a.json"))
    two = _site(tmp_path / "two", ("index.json", "subjects/a.json", "subjects/b.json"))
    assert pack(one) == pack(two)


def test_layout_is_api_v1_and_sorted(tmp_path: Path) -> None:
    data = pack(_site(tmp_path / "site", ("subjects/b.json", "index.json", "subjects/a.json")))
    assert _names(data) == ["api/v1/index.json", "api/v1/subjects/a.json", "api/v1/subjects/b.json"]


def test_members_have_fixed_metadata_and_gzip_has_no_timestamp(tmp_path: Path) -> None:
    data = pack(_site(tmp_path / "site"))
    assert data[4:8] == b"\0\0\0\0"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            assert (member.mtime, member.uid, member.gid, member.mode) == (0, 0, 0, 0o644)
    with gzip.open(io.BytesIO(data)) as gz:
        assert gz.read(4)


def test_content_is_kept_and_other_site_files_are_left_out(tmp_path: Path) -> None:
    site = _site(tmp_path / "site")
    with tarfile.open(fileobj=io.BytesIO(pack(site)), mode="r:gz") as tar:
        member = tar.extractfile("api/v1/index.json")
        assert member is not None
        assert member.read() == (site / "api/v1/index.json").read_bytes()


def test_missing_or_empty_api_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(PackError):
        pack(tmp_path)
    (tmp_path / "api" / "v1").mkdir(parents=True)
    with pytest.raises(PackError):
        pack(tmp_path)


def test_write_makes_a_sha256sum_file(tmp_path: Path) -> None:
    archive, checksum = write(_site(tmp_path / "site"), tmp_path / "dist")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.name == ARCHIVE
    assert checksum.read_text(encoding="utf-8") == f"{digest}  {ARCHIVE}\n"


def test_main_reports_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--site", str(tmp_path), "--out", str(tmp_path / "dist")]) == 1
    assert "build the site first" in capsys.readouterr().err
    assert main(["--site", str(_site(tmp_path / "ok")), "--out", str(tmp_path / "dist")]) == 0
