"""Pack the built ``api/v1/`` documents into one reproducible archive for a release.

    python -m canitrace.site.publish --site site --out dist

Writes ``canitrace-api-v1.tar.gz`` and ``canitrace-api-v1.tar.gz.sha256`` (``sha256sum`` format)
into --out. The archive holds every file under ``<site>/api/v1/`` as ``api/v1/...``, in sorted
order with fixed owner, mode and modification time and an unset gzip timestamp, so the same
documents always give the same bytes. Exits 0 when both files were written, 1 otherwise.
"""

import argparse
import gzip
import hashlib
import io
import sys
import tarfile
from collections.abc import Sequence
from pathlib import Path

ARCHIVE = "canitrace-api-v1.tar.gz"
ROOT = "api/v1"


class PackError(Exception):
    """The site holds no api/v1 documents to pack."""


def pack(site: Path) -> bytes:
    """The gzip-compressed tar of ``site/api/v1``, identical for identical files."""
    root = site / ROOT
    if not root.is_dir():
        raise PackError(f"{root} is not a directory; build the site first")
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if not files:
        raise PackError(f"{root} holds no files")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for path in files:
            data = path.read_bytes()
            info = tarfile.TarInfo(f"{ROOT}/{path.relative_to(root).as_posix()}")
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def write(site: Path, out: Path) -> tuple[Path, Path]:
    """Write the archive and its checksum file into ``out``; return both paths."""
    data = pack(site)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / ARCHIVE
    checksum = out / f"{ARCHIVE}.sha256"
    archive.write_bytes(data)
    checksum.write_text(f"{hashlib.sha256(data).hexdigest()}  {ARCHIVE}\n", encoding="utf-8")
    return archive, checksum


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.site.publish",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--site", type=Path, default=Path("site"), help="the built site")
    parser.add_argument("--out", type=Path, default=Path("dist"), help="output directory")
    args = parser.parse_args(argv)
    try:
        paths = write(args.site, args.out)
    except PackError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
