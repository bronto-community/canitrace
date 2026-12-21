"""Stored evidence: one bundle per run, named by its evidence digest (ADR-0005, ADR-0024).

A bundle is a gzip-compressed tar of one run directory as the runner left it: ``manifest.json``,
``evidence-index.json`` and every file the index lists, at the path it lists, and nothing else.
It is named ``<digest>.tar.gz``, where ``<digest>`` is the SHA-256 of the evidence index: the
digest a result names as its evidence. Packing is deterministic (sorted members, no times, owners
or modes beyond 0644).

Verifying a bundle re-hashes everything: the index against the digest it is named by, the
manifest against the digest the index names, and every file against its entry in the index. A
bundle with a missing, changed or extra file is refused. Because the committed results name the
same index digests, a verified bundle is exactly the evidence its result was scored from.

Bundles are stored as assets of GitHub releases, tagged ``evidence-YYYY-MM-DD`` after the UTC
date the run started (the index's ``started_at``). From ``SHARDED_FROM`` on a day is split into 16
releases, ``evidence-YYYY-MM-DD-<h>``, ``<h>`` being the first hex character of the bundle's digest,
because a full measuring pass no longer fits GitHub's cap of assets per release. Where a bundle
lives follows from the committed documents alone. Before upload they are kept in a local
store, a flat directory of bundles (``evidence-store/`` by default, never committed).
"""

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from canitrace.documents import DocumentError, canonical_json, digest, validate
from canitrace.evidence import privacy
from canitrace.results import Entry

Doc = dict[str, Any]

MANIFEST_FILE = "manifest.json"
INDEX_FILE = "evidence-index.json"
SUFFIX = ".tar.gz"
TAG_PREFIX = "evidence-"
DEFAULT_STORE = Path("evidence-store")
DEFAULT_RUNS = Path("evidence-runs")
SHARDED_FROM = "2026-12-19"
"""First UTC day whose releases are sharded by the first hex character of the bundle digest.
Earlier days keep one release per day, so every existing release and link stays valid."""
MAX_ASSETS = 1000
"""GitHub's limit of assets per release."""
MAX_BYTES = 1 << 30
"""Most uncompressed bytes a bundle may hold; a guard against decompression bombs."""
_HEX = frozenset("0123456789abcdef")


class EvidenceError(ValueError):
    """Evidence is missing, does not verify, or could not be stored or fetched."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_digest(value: str) -> bool:
    return len(value) == 64 and set(value) <= _HEX


def bundle_name(evidence: str) -> str:
    if not is_digest(evidence):
        raise EvidenceError([f"{evidence!r} is not a SHA-256 digest"])
    return evidence + SUFFIX


def release_tag(index: Doc, evidence: str) -> str:
    """The release a run's bundle is stored in: the UTC date the run started and, from
    ``SHARDED_FROM`` on, the first hex character of the bundle's digest."""
    day = cast(str, index["started_at"])[:10]
    if day < SHARDED_FROM:
        return TAG_PREFIX + day
    if not is_digest(evidence):
        raise EvidenceError([f"{evidence!r} is not a SHA-256 digest"])
    return f"{TAG_PREFIX}{day}-{evidence[0]}"


# --- bundles ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Bundle:
    """The verified evidence of one run."""

    digest: str
    manifest: Doc
    index: Doc
    files: Mapping[str, bytes]
    """Every file of the run by its path, the manifest and the index included."""

    @property
    def tag(self) -> str:
        return release_tag(self.index, self.digest)


def _document(data: bytes, kind: str, where: str) -> Doc:
    try:
        document = json.loads(data)
        found = validate(document)
    except (ValueError, DocumentError) as error:
        raise EvidenceError([f"{where}: {error}"]) from error
    if found != kind:
        raise EvidenceError([f"{where}: a {found} document, not a {kind}"])
    if canonical_json(document) != data:
        raise EvidenceError([f"{where}: not in canonical form"])
    return cast(Doc, document)


def check_files(files: Mapping[str, bytes], evidence: str) -> Bundle:
    """The run's files as a Bundle once every digest checks out. Raises EvidenceError."""
    missing = [name for name in (INDEX_FILE, MANIFEST_FILE) if name not in files]
    if missing:
        raise EvidenceError([f"{evidence}: no {', '.join(missing)}"])
    found = sha256(files[INDEX_FILE])
    if found != evidence:
        raise EvidenceError([f"{evidence}: the evidence index has digest {found}"])
    index = _document(files[INDEX_FILE], "evidence-index", f"{evidence}/{INDEX_FILE}")
    manifest = _document(files[MANIFEST_FILE], "run-manifest", f"{evidence}/{MANIFEST_FILE}")
    problems: list[str] = []
    if digest(manifest) != index["manifest_sha256"]:
        problems.append(f"{evidence}: the manifest is not the one the evidence index names")
    listed = {cast(str, a["path"]): cast(Doc, a) for a in index["artifacts"]}
    for path in sorted(set(listed) & {INDEX_FILE, MANIFEST_FILE}):
        problems.append(f"{evidence}: the evidence index lists {path} as an artifact")
    extra = sorted(set(files) - set(listed) - {INDEX_FILE, MANIFEST_FILE})
    if extra:
        problems.append(f"{evidence}: files the evidence index does not list: {extra}")
    for path, artifact in sorted(listed.items()):
        data = files.get(path)
        if data is None:
            problems.append(f"{evidence}/{path}: missing")
        elif len(data) != artifact["size_bytes"] or sha256(data) != artifact["sha256"]:
            problems.append(f"{evidence}/{path}: does not match its evidence index")
    if problems:
        raise EvidenceError(problems)
    return Bundle(evidence, manifest, index, dict(files))


def read_run(run_dir: Path) -> Bundle:
    """A run directory as the runner left it, verified. Raises EvidenceError."""
    try:
        index_bytes = (run_dir / INDEX_FILE).read_bytes()
        files = {INDEX_FILE: index_bytes, MANIFEST_FILE: (run_dir / MANIFEST_FILE).read_bytes()}
        # The schema keeps artifact paths relative and free of "..", so they stay in run_dir.
        index = _document(index_bytes, "evidence-index", str(run_dir / INDEX_FILE))
        for artifact in index["artifacts"]:
            files[artifact["path"]] = (run_dir / artifact["path"]).read_bytes()
    except OSError as error:
        raise EvidenceError([f"{run_dir}: {error}"]) from error
    return check_files(files, sha256(index_bytes))


def private(bundle: Bundle, machine: privacy.Machine | None = None) -> Bundle:
    """The bundle, unless it holds a secret or a detail of this machine. Raises EvidenceError."""
    found = privacy.findings(bundle.files, machine)
    if found:
        raise EvidenceError([f"{bundle.digest}: {line}" for line in found])
    return bundle


def pack(bundle: Bundle) -> bytes:
    """The bundle as a deterministic .tar.gz."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data in sorted(bundle.files.items()):
            info = tarfile.TarInfo(path)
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


def unpack(data: bytes, evidence: str) -> Bundle:
    """A stored bundle, verified against the digest it is named by. Raises EvidenceError.

    Only regular files are read, each once, and never more than MAX_BYTES in all; nothing is
    written to disk.
    """
    files: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for member in tar:
                if not member.isreg():
                    raise EvidenceError([f"{evidence}: {member.name!r} is not a regular file"])
                if member.name in files:
                    raise EvidenceError([f"{evidence}: {member.name!r} appears twice"])
                total += member.size
                if total > MAX_BYTES:
                    raise EvidenceError([f"{evidence}: more than {MAX_BYTES} bytes unpacked"])
                stream = tar.extractfile(member)
                if stream is None:  # pragma: no cover (regular files always have a stream)
                    raise EvidenceError([f"{evidence}: {member.name!r} is unreadable"])
                files[member.name] = stream.read()
    except (tarfile.TarError, OSError, EOFError, zlib.error) as error:
        raise EvidenceError([f"{evidence}: not a readable bundle: {error}"]) from error
    return check_files(files, evidence)


def extract(bundle: Bundle, out: Path) -> Path:
    """Write the run's files to ``out/<digest>/``, laid out as the runner left them.

    An existing directory is kept if it holds the same verified run, refused otherwise.
    """
    target = out / bundle.digest
    if target.exists():
        if read_run(target).files != bundle.files:  # pragma: no cover (read_run verifies)
            raise EvidenceError([f"{target}: holds other files"])
        return target
    staging = out / (bundle.digest + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    for path, data in bundle.files.items():
        (staging / path).parent.mkdir(parents=True, exist_ok=True)
        (staging / path).write_bytes(data)
    staging.rename(target)
    return target


# --- stores ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Wanted:
    """A committed evidence digest and the release its bundle belongs to."""

    digest: str
    tag: str
    where: str
    """The result entry and repeat that name it, for messages."""


def committed(entries: Iterable[Entry]) -> list[Wanted]:
    """Every evidence digest the committed results name, in order, each once."""
    wanted: dict[str, Wanted] = {}
    for entry in entries:
        for number, index in enumerate(entry.indexes):
            evidence = digest(index)
            wanted.setdefault(
                evidence,
                Wanted(evidence, release_tag(index, evidence), f"{entry.directory}/{number}"),
            )
    return list(wanted.values())


class Store(Protocol):
    def names(self, tag: str) -> frozenset[str]:
        """The bundle file names stored for ``tag``."""
        ...

    def fetch(self, wanted: Sequence[Wanted]) -> dict[str, bytes]:
        """The stored bytes of each wanted bundle that is there, by digest."""
        ...


class LocalStore:
    """A flat directory of bundles, the staging area before upload and a download cache."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, evidence: str) -> Path:
        return self.root / bundle_name(evidence)

    def names(self, tag: str) -> frozenset[str]:
        if not self.root.is_dir():
            return frozenset()
        return frozenset(p.name for p in self.root.glob("*" + SUFFIX))

    def fetch(self, wanted: Sequence[Wanted]) -> dict[str, bytes]:
        return {
            w.digest: self.path(w.digest).read_bytes()
            for w in wanted
            if self.path(w.digest).is_file()
        }

    def put(self, bundle: Bundle) -> Path:
        """Store the bundle; an existing one that verifies is kept as it is."""
        path = self.path(bundle.digest)
        if path.is_file():
            try:
                unpack(path.read_bytes(), bundle.digest)
                return path
            except EvidenceError:
                pass
        self.root.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        partial.write_bytes(pack(bundle))
        partial.replace(path)
        return path


Gh = Callable[[Sequence[str]], subprocess.CompletedProcess[bytes]]


def run_gh(repo: str | None) -> Gh:
    """Run the GitHub CLI, which brings its own authentication (``gh auth`` or GH_TOKEN).

    ``repo`` (OWNER/NAME) is passed as GH_REPO; without it gh uses the checkout's remote.
    """

    def run(args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        gh = shutil.which("gh")
        if gh is None:
            raise EvidenceError(["the GitHub CLI (gh) is needed to reach release assets"])
        env = dict(os.environ)
        if repo:
            env["GH_REPO"] = repo
        return subprocess.run(  # noqa: S603 (fixed argument list, no shell)
            [gh, *args], capture_output=True, env=env, timeout=900, check=False
        )

    return run


class GitHubStore:
    """Bundles as assets of the ``evidence-YYYY-MM-DD[-<h>]`` releases of a GitHub repository."""

    def __init__(self, gh: Gh) -> None:
        self.gh = gh
        self._names: dict[str, frozenset[str]] = {}

    def _ok(self, args: Sequence[str]) -> bytes:
        done = self.gh(args)
        if done.returncode != 0:
            message = done.stderr.decode("utf-8", "replace").strip()
            raise EvidenceError([f"gh {' '.join(args[:3])}: {message}"])
        return done.stdout

    def _release(self, tag: str) -> str | None:
        """The id of the release tagged ``tag``, or None when there is none."""
        done = self.gh(["api", f"repos/{{owner}}/{{repo}}/releases/tags/{tag}", "--jq", ".id"])
        if done.returncode == 0:
            return done.stdout.decode("utf-8").strip()
        if b"HTTP 404" in done.stderr:
            return None
        raise EvidenceError([f"release {tag}: {done.stderr.decode('utf-8', 'replace').strip()}"])

    def names(self, tag: str) -> frozenset[str]:
        if tag not in self._names:
            release = self._release(tag)
            listed = (
                b""
                if release is None
                else self._ok(
                    [
                        "api",
                        "--paginate",
                        f"repos/{{owner}}/{{repo}}/releases/{release}/assets?per_page=100",
                        "--jq",
                        ".[].name",
                    ]
                )
            )
            self._names[tag] = frozenset(listed.decode("utf-8").split())
        return self._names[tag]

    def fetch(self, wanted: Sequence[Wanted]) -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        by_tag: dict[str, list[Wanted]] = {}
        for w in wanted:
            by_tag.setdefault(w.tag, []).append(w)
        for tag, group in sorted(by_tag.items()):
            present = [w for w in group if bundle_name(w.digest) in self.names(tag)]
            if not present:
                continue
            with tempfile.TemporaryDirectory(prefix="canitrace-evidence-") as tmp:
                patterns = [arg for w in present for arg in ("--pattern", bundle_name(w.digest))]
                self._ok(["release", "download", tag, "--dir", tmp, *patterns])
                for w in present:
                    path = Path(tmp) / bundle_name(w.digest)
                    if path.is_file():
                        found[w.digest] = path.read_bytes()
        return found

    def upload(self, tag: str, paths: Sequence[Path]) -> None:
        """Create the day's release if needed, then upload the bundles not yet there."""
        if self._release(tag) is None:
            day = tag.removeprefix(TAG_PREFIX)
            shard = f" (shard {day[11:]})" if len(day) > 10 else ""
            day = day[:10]
            self._ok(
                [
                    "release",
                    "create",
                    tag,
                    "--title",
                    f"Evidence of runs started {day}{shard}",
                    "--notes",
                    f"Evidence bundles of the runs that started on {day} (UTC), one per run, "
                    "named by the SHA-256 of its evidence index (ADR-0024). Verify one with "
                    "`python -m canitrace.evidence verify <file>`.",
                    "--prerelease",
                    "--latest=false",
                ]
            )
        self._names.pop(tag, None)
        for start in range(0, len(paths), 50):
            self._ok(["release", "upload", tag, *(str(p) for p in paths[start : start + 50])])
        self._names.pop(tag, None)


def open_store(source: str) -> Store:
    """``github`` (the checkout's repository, or GH_REPO), ``github:OWNER/NAME``, or a
    directory holding bundles."""
    if source == "github":
        return GitHubStore(run_gh(None))
    if source.startswith("github:"):
        return GitHubStore(run_gh(source.removeprefix("github:")))
    return LocalStore(Path(source))


# --- operations ------------------------------------------------------------------------------


def check_stored(wanted: Sequence[Wanted], store: Store, *, download: bool = True) -> list[str]:
    """Problems with the stored evidence of ``wanted``: absent, or (with ``download``) not
    verifying against the committed digest. Empty when every bundle is there and verifies."""
    problems: list[str] = []
    present: list[Wanted] = []
    for w in wanted:
        if bundle_name(w.digest) in store.names(w.tag):
            present.append(w)
        else:
            problems.append(f"{w.where}: evidence {w.digest} is not stored (release {w.tag})")
    if download and present:
        fetched = store.fetch(present)
        for w in present:
            data = fetched.get(w.digest)
            if data is None:
                problems.append(f"{w.where}: evidence {w.digest} could not be fetched")
                continue
            try:
                unpack(data, w.digest)
            except EvidenceError as error:
                problems.extend(f"{w.where}: {p}" for p in error.problems)
    return problems


def find_runs(roots: Iterable[Path]) -> dict[str, Path]:
    """Run directories under ``roots`` by the digest of their evidence index, first found."""
    runs: dict[str, Path] = {}
    for root in roots:
        for index in sorted(root.rglob(INDEX_FILE)):
            runs.setdefault(sha256(index.read_bytes()), index.parent)
    return runs


def upload_plan(
    wanted: Sequence[Wanted], local: LocalStore, remote: Store
) -> tuple[dict[str, list[Path]], list[str]]:
    """Per release, the local bundles to upload; and the problems that block uploading.

    Every bundle to upload is verified and scanned for private details first.
    """
    plan: dict[str, list[Path]] = {}
    problems: list[str] = []
    by_tag: dict[str, list[Wanted]] = {}
    for w in wanted:
        by_tag.setdefault(w.tag, []).append(w)
    for tag, group in sorted(by_tag.items()):
        there = remote.names(tag)
        new = [w for w in group if bundle_name(w.digest) not in there]
        for w in new:
            path = local.path(w.digest)
            if not path.is_file():
                problems.append(
                    f"{w.where}: evidence {w.digest} is neither stored nor in {local.root}"
                )
                continue
            try:
                private(unpack(path.read_bytes(), w.digest))
            except EvidenceError as error:
                problems.extend(error.problems)
                continue
            plan.setdefault(tag, []).append(path)
        if len(there) + len(plan.get(tag, [])) > MAX_ASSETS:
            problems.append(f"release {tag} would hold more than {MAX_ASSETS} assets")
    return plan, problems
