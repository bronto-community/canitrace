"""Stored evidence (ADR-0024): bundles, verification, privacy, stores and the commands."""

import copy
import io
import json
import re
import subprocess
import tarfile
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from canitrace import evidence
from canitrace.documents import canonical_json, digest
from canitrace.evidence import (
    INDEX_FILE,
    MANIFEST_FILE,
    Bundle,
    EvidenceError,
    GitHubStore,
    LocalStore,
    Wanted,
    bundle_name,
    check_stored,
    committed,
    extract,
    pack,
    privacy,
    read_run,
    release_tag,
    unpack,
    upload_plan,
)
from canitrace.evidence import __main__ as evidence_cli
from canitrace.results import RESULT_FILE, load_results
from canitrace.results import __main__ as results_cli
from canitrace.runner import evidence as runner_evidence
from canitrace.site import SiteError, build
from tests.results_helpers import RESULTS
from tests.results_helpers import committed as committed_entry

MACHINE = privacy.Machine("build-host-7.example.net", "alice", "/home/alice", ("s3cr3t-value-42",))
"""A made-up machine, so that the scan does not depend on where the tests run."""


def _measurement(tmp_path: Path, scenario: str = "chat.basic.v1") -> Path:
    """A measurement as canitrace.measure writes it, with made-up raw evidence."""
    template = committed_entry("openai-python", "L3", scenario)
    directory = tmp_path / "measurements" / "openai-python" / "L3" / scenario
    indexes: list[dict[str, object]] = []
    for number, manifest in enumerate(template.manifests):
        run = directory / manifest["run_id"]
        run.mkdir(parents=True)
        runner_evidence.write_document(run / MANIFEST_FILE, manifest)
        entries = runner_evidence.run_entries("requirements.txt")
        for entry in entries:
            (run / entry.path).parent.mkdir(parents=True, exist_ok=True)
            content = "" if entry.kind == "otlp-logs" else f"{entry.kind} of repeat {number}\n"
            (run / entry.path).write_text(content, encoding="utf-8")
        old = template.indexes[number]
        index = runner_evidence.build_index(
            run,
            entries,
            manifest=manifest,
            started_at=old["started_at"],
            finished_at=old["finished_at"],
            exit_code=0,
            timed_out=False,
        )
        runner_evidence.write_document(run / INDEX_FILE, index)
        indexes.append(index)
    result = copy.deepcopy(template.result)
    result["inputs"]["evidence"] = [digest(index) for index in indexes]
    (directory / RESULT_FILE).write_bytes(canonical_json(result))
    return directory


def _run(measurement: Path) -> Path:
    return sorted(p for p in measurement.iterdir() if p.is_dir())[0]


def _tar(members: Sequence[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def _member(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


# --- bundles ---------------------------------------------------------------------------------


def test_a_bundle_round_trips_and_is_named_by_the_evidence_digest(tmp_path: Path) -> None:
    run = _run(_measurement(tmp_path))
    bundle = read_run(run)
    assert bundle.digest == evidence.sha256((run / INDEX_FILE).read_bytes())
    data = pack(bundle)
    assert pack(read_run(run)) == data, "packing is deterministic"
    again = unpack(data, bundle.digest)
    assert again.files == bundle.files
    assert set(again.files) == {
        INDEX_FILE,
        MANIFEST_FILE,
        *(a["path"] for a in bundle.index["artifacts"]),
    }
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            assert (member.mtime, member.uid, member.gid, member.mode) == (0, 0, 0, 0o644)
            assert (member.uname, member.gname) == ("", "")


def test_extract_lays_the_run_out_as_the_runner_left_it(tmp_path: Path) -> None:
    run = _run(_measurement(tmp_path))
    bundle = read_run(run)
    target = extract(bundle, tmp_path / "out")
    assert target == tmp_path / "out" / bundle.digest
    assert read_run(target).files == bundle.files
    assert extract(bundle, tmp_path / "out") == target, "extracting again keeps it"


def _change_artifact(run: Path) -> None:
    (run / "stdout.txt").write_text("changed\n", encoding="utf-8")


def _drop_artifact(run: Path) -> None:
    (run / "otlp-traces.jsonl").unlink()


def _change_manifest(run: Path) -> None:
    data = (run / MANIFEST_FILE).read_bytes()
    (run / MANIFEST_FILE).write_bytes(data.replace(b'"created_at":"2026', b'"created_at":"2025'))


def _break_index(run: Path) -> None:
    (run / INDEX_FILE).write_text("{}\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_change_artifact, "does not match"),
        (_drop_artifact, "No such file"),
        (_change_manifest, "not the one the evidence index names"),
        (_break_index, "evidence-index"),
    ],
)
def test_a_changed_run_is_refused(
    tmp_path: Path, change: Callable[[Path], object], message: str
) -> None:
    run = _run(_measurement(tmp_path))
    change(run)
    with pytest.raises(EvidenceError, match=message):
        read_run(run)


def test_a_bundle_is_verified_against_the_digest_it_is_named_by(tmp_path: Path) -> None:
    bundle = read_run(_run(_measurement(tmp_path)))
    with pytest.raises(EvidenceError, match="has digest"):
        unpack(pack(bundle), "0" * 64)


def test_a_bundle_with_an_extra_file_is_refused(tmp_path: Path) -> None:
    bundle = read_run(_run(_measurement(tmp_path)))
    members = [_member(p, d) for p, d in sorted(bundle.files.items())]
    data = _tar([*members, _member("notes.txt", b"not evidence\n")])
    with pytest.raises(EvidenceError, match="does not list"):
        unpack(data, bundle.digest)


def test_a_bundle_with_a_link_or_a_duplicate_is_refused(tmp_path: Path) -> None:
    bundle = read_run(_run(_measurement(tmp_path)))
    link = tarfile.TarInfo("stdout.txt")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    with pytest.raises(EvidenceError, match="not a regular file"):
        unpack(_tar([(link, b"")]), bundle.digest)
    twice = [_member("stdout.txt", b"a"), _member("stdout.txt", b"b")]
    with pytest.raises(EvidenceError, match="appears twice"):
        unpack(_tar(twice), bundle.digest)


def test_an_unreadable_or_oversized_bundle_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = read_run(_run(_measurement(tmp_path)))
    with pytest.raises(EvidenceError, match="not a readable bundle"):
        unpack(b"not a tarball", bundle.digest)
    monkeypatch.setattr(evidence, "MAX_BYTES", 100)
    with pytest.raises(EvidenceError, match="more than 100 bytes"):
        unpack(pack(bundle), bundle.digest)


def test_bundles_are_named_by_digest_and_stored_by_day() -> None:
    assert bundle_name("a" * 64) == "a" * 64 + ".tar.gz"
    with pytest.raises(EvidenceError, match="not a SHA-256"):
        bundle_name("../../etc/passwd")
    old = {"started_at": "2026-12-18T23:59:59Z"}
    assert release_tag(old, "a" * 64) == "evidence-2026-12-18"
    assert release_tag(old, "f" * 64) == "evidence-2026-12-18"


def test_releases_are_sharded_by_digest_from_the_cut_over_day() -> None:
    assert evidence.SHARDED_FROM == "2026-12-19"
    first = {"started_at": "2026-12-19T00:00:00Z"}
    assert release_tag(first, "a" + "0" * 63) == "evidence-2026-12-19-a"
    assert release_tag(first, "3" + "f" * 63) == "evidence-2026-12-19-3"
    later = {"started_at": "2027-01-02T12:00:00Z"}
    assert release_tag(later, "c" * 64) == "evidence-2027-01-02-c"
    with pytest.raises(EvidenceError, match="not a SHA-256"):
        release_tag(first, "xyz")


def test_committed_evidence_fits_its_releases() -> None:
    wanted = committed(load_results(RESULTS))
    assert len({w.digest for w in wanted}) == len(wanted)
    per_tag: dict[str, int] = {}
    for w in wanted:
        per_tag[w.tag] = per_tag.get(w.tag, 0) + 1
    assert max(per_tag.values()) <= evidence.MAX_ASSETS


# --- privacy ---------------------------------------------------------------------------------

LEAKS = {
    "a private key": b"-----BEGIN OPENSSH PRIVATE KEY-----",
    "a GitHub token": b"token ghp_" + b"a1" * 18,
    "an AWS access key id": b"AKIA" + b"Q" * 16,
    "a Google API key": b"key=AIza" + b"x" * 35,
    "an API key (sk-...)": b"sk-proj-" + b"Ab3" * 8,
    "a bearer token": b"Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
    "a home directory": b'"/Users/someone/project"',
    "this machine's host name": b"host=build-host-7",
    "this machine's user name": b"owner: Alice",
    "this machine's home directory": b"cwd=/home/alice/canitrace",
    "the value of a secret environment variable": b"x s3cr3t-value-42 y",
}


@pytest.mark.parametrize("label", sorted(LEAKS))
def test_private_details_are_found_without_repeating_them(label: str) -> None:
    found = privacy.findings({"stderr.txt": b"ok\n" + LEAKS[label]}, MACHINE)
    assert any(f.startswith(f"stderr.txt: {label} at byte ") for f in found), found
    assert all(LEAKS[label].decode() not in f for f in found)


def test_sandbox_names_and_dummy_keys_are_not_private() -> None:
    files = {
        "otlp-traces.jsonl": b'{"host.name":"subject"} {"hostname=obi"} http://mock:8080/v1',
        "stdout.txt": " ".join(privacy.DUMMY_VALUES).encode(),
        "mock-journal.jsonl": b'{"header_names":["authorization","x-api-key"]}',
    }
    assert privacy.findings(files, MACHINE) == []
    sandbox = privacy.Machine("subject", "root", "/", ())
    assert privacy.findings({"a": b"subject root /usr"}, sandbox) == []


def test_the_current_machine_is_described_from_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOME_API_TOKEN", "value-long-enough")
    monkeypatch.setenv("SHORT_KEY", "short")
    monkeypatch.setenv("OPENAI_API_KEY", privacy.DUMMY_VALUES[0])
    machine = privacy.Machine.current()
    assert "value-long-enough" in machine.secrets
    assert "short" not in machine.secrets
    assert privacy.DUMMY_VALUES[0] not in machine.secrets


def test_a_run_with_private_details_is_not_packed(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    run = _run(measurement)
    (run / "stderr.txt").write_text("cwd=/home/alice/canitrace\n", encoding="utf-8")
    # Rebuild the index over the changed file, as the runner would have written it.
    manifest = json.loads((run / MANIFEST_FILE).read_bytes())
    old = json.loads((run / INDEX_FILE).read_bytes())
    (run / INDEX_FILE).unlink()
    index = runner_evidence.build_index(
        run,
        runner_evidence.run_entries("requirements.txt"),
        manifest=manifest,
        started_at=old["started_at"],
        finished_at=old["finished_at"],
        exit_code=0,
        timed_out=False,
    )
    runner_evidence.write_document(run / INDEX_FILE, index)
    with pytest.raises(EvidenceError, match=r"stderr\.txt: this machine's home directory"):
        evidence.private(read_run(run), MACHINE)


# --- stores ----------------------------------------------------------------------------------


def _wanted(bundle: Bundle) -> Wanted:
    return Wanted(bundle.digest, bundle.tag, "entry/0")


def test_the_local_store_keeps_verified_bundles(tmp_path: Path) -> None:
    bundle = read_run(_run(_measurement(tmp_path)))
    store = LocalStore(tmp_path / "store")
    assert store.names("any") == frozenset()
    path = store.put(bundle)
    assert path.name == bundle_name(bundle.digest)
    assert store.names("any") == {path.name}
    assert store.fetch([_wanted(bundle)]) == {bundle.digest: path.read_bytes()}
    path.write_bytes(b"corrupt")
    store.put(bundle)
    assert unpack(path.read_bytes(), bundle.digest).files == bundle.files


def test_check_stored_finds_absent_and_corrupt_bundles(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    bundles = [read_run(run) for run in sorted(p for p in measurement.iterdir() if p.is_dir())]
    store = LocalStore(tmp_path / "store")
    wanted = [_wanted(b) for b in bundles]
    assert len(check_stored(wanted, store)) == 3
    for bundle in bundles:
        store.put(bundle)
    assert check_stored(wanted, store) == []
    store.path(bundles[1].digest).write_bytes(pack(bundles[0]))
    problems = check_stored(wanted, store)
    assert len(problems) == 1
    assert "has digest" in problems[0]
    assert check_stored(wanted, store, download=False) == []


class FakeGh:
    """The GitHub CLI against made-up releases: tag to asset name to bytes."""

    def __init__(self, releases: dict[str, dict[str, bytes]]) -> None:
        self.releases = releases
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        args = list(args)
        self.calls.append(args)
        ok = subprocess.CompletedProcess(args, 0, b"", b"")
        if args[0] == "api" and "/releases/tags/" in args[1]:
            tag = args[1].rsplit("/", 1)[1]
            if tag not in self.releases:
                return subprocess.CompletedProcess(args, 1, b"", b"gh: Not Found (HTTP 404)")
            return subprocess.CompletedProcess(args, 0, f"{tag}\n".encode(), b"")
        if args[:2] == ["api", "--paginate"]:
            tag = args[2].split("/")[4]
            return subprocess.CompletedProcess(args, 0, "\n".join(self.releases[tag]).encode(), b"")
        if args[:2] == ["release", "download"]:
            tag, out = args[2], Path(args[args.index("--dir") + 1])
            for name in args[args.index("--dir") + 3 :: 2]:
                (out / name).write_bytes(self.releases[tag][name])
            return ok
        if args[:2] == ["release", "create"]:
            self.releases[args[2]] = {}
            return ok
        if args[:2] == ["release", "upload"]:
            for path in map(Path, args[3:]):
                self.releases[args[2]][path.name] = path.read_bytes()
            return ok
        raise AssertionError(args)


def test_the_github_store_lists_downloads_and_uploads(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    bundles = [read_run(run) for run in sorted(p for p in measurement.iterdir() if p.is_dir())]
    local = LocalStore(tmp_path / "store")
    for bundle in bundles:
        local.put(bundle)
    wanted = [_wanted(b) for b in bundles]
    gh = FakeGh({})
    remote = GitHubStore(gh)
    assert check_stored(wanted, remote)  # nothing uploaded yet

    plan, problems = upload_plan(wanted, local, remote)
    assert problems == []
    for tag, paths in plan.items():
        remote.upload(tag, paths)
    create = next(c for c in gh.calls if c[:2] == ["release", "create"])
    assert "--latest=false" in create
    assert "--prerelease" in create
    assert check_stored(wanted, remote) == []
    assert upload_plan(wanted, local, remote) == ({}, []), "nothing is uploaded twice"


def test_upload_refuses_what_it_cannot_vouch_for(tmp_path: Path) -> None:
    measurement = _measurement(tmp_path)
    bundles = [read_run(run) for run in sorted(p for p in measurement.iterdir() if p.is_dir())]
    local = LocalStore(tmp_path / "store")
    local.put(bundles[0])
    local.path(bundles[1].digest).write_bytes(b"corrupt")
    tag = bundles[0].tag
    full = GitHubStore(FakeGh({tag: {f"{n:064x}.tar.gz": b"" for n in range(1000)}}))
    plan, problems = upload_plan([_wanted(b) for b in bundles], local, full)
    assert plan == {tag: [local.path(bundles[0].digest)]}
    assert any("neither stored nor in" in p for p in problems)
    assert any("not a readable bundle" in p for p in problems)
    assert any("more than 1000 assets" in p for p in problems)


def test_a_github_error_is_reported() -> None:
    def failing(args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(list(args), 1, b"", b"HTTP 401: Bad credentials")

    with pytest.raises(EvidenceError, match="Bad credentials"):
        GitHubStore(failing).names("evidence-2026-12-08")


# --- the commands ----------------------------------------------------------------------------


def test_results_add_packs_the_evidence_and_check_verifies_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    measurement = _measurement(tmp_path)
    root, store = tmp_path / "results", tmp_path / "store"
    args = ["add", str(measurement), "--to", str(root), "--evidence-store", str(store)]
    assert results_cli.main(args) == 0
    assert len(list(store.glob("*.tar.gz"))) == 3
    assert not list(root.rglob("*.jsonl")), "raw evidence stays out of the results tree"
    assert results_cli.main(["check", "--results", str(root), "--evidence", str(store)]) == 0
    assert "all 3 evidence bundles verified" in capsys.readouterr().out

    next(store.glob("*.tar.gz")).unlink()
    assert results_cli.main(["check", "--results", str(root), "--evidence", str(store)]) == 1
    assert re.search(
        r"is not stored \(release evidence-\d{4}-\d{2}-\d{2}(-[0-9a-f])?\)", capsys.readouterr().err
    )


def test_evidence_fetch_verify_and_collect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    measurement = _measurement(tmp_path)
    root, store = tmp_path / "results", tmp_path / "store"
    add = ["add", str(measurement), "--to", str(root), "--without-evidence"]
    assert results_cli.main(add) == 0
    collect = ["collect", str(tmp_path / "measurements"), "--results", str(root)]
    assert evidence_cli.main([*collect, "--store", str(store)]) == 0
    assert "3 of 3 committed runs packed" in capsys.readouterr().out

    bundles = sorted(store.glob("*.tar.gz"))
    assert evidence_cli.main(["verify", *map(str, bundles)]) == 0
    assert capsys.readouterr().out.count("verified") == 3

    first = bundles[0].name.removesuffix(".tar.gz")
    out = tmp_path / "runs"
    fetch = ["fetch", first, "--from", str(store), "--results", str(root)]
    assert evidence_cli.main([*fetch, "--store", str(tmp_path / "cache"), "--out", str(out)]) == 0
    assert capsys.readouterr().out.strip() == str(out / first)
    assert (tmp_path / "cache" / bundles[0].name).is_file()
    assert evidence_cli.main([*fetch[:2], "--results", str(root), "--from", str(tmp_path)]) == 1

    bundles[0].rename(tmp_path / "elsewhere.tar.gz")
    bundles[1].write_bytes(b"corrupt")
    assert evidence_cli.main(["verify", str(bundles[1])]) == 1
    assert "not a readable bundle" in capsys.readouterr().err
    assert evidence_cli.main(["collect", str(tmp_path / "nowhere"), "--results", str(root)]) == 1
    assert "no run found" in capsys.readouterr().err


def test_fetch_of_an_unknown_digest_needs_a_tag(capsys: pytest.CaptureFixture[str]) -> None:
    assert evidence_cli.main(["fetch", "f" * 64, "--from", "/nonexistent"]) == 1
    assert "give --tag" in capsys.readouterr().err


# --- the site --------------------------------------------------------------------------------

URL = "https://github.com/example/canitrace/releases/download"


def test_site_links_every_evidence_digest_to_its_bundle() -> None:
    # Each setup's page carries the provenance of its results (ADR-0027, level 4).
    pages = build(RESULTS, URL)
    without = build(RESULTS)
    for entry in load_results(RESULTS):
        if entry.subject_id != "openai-python":
            continue
        page = f"subjects/openai-python/{entry.layer}.html"
        provenance = pages[page].decode("utf-8").split('id="provenance"', 1)[1]
        for index in entry.indexes:
            href = f"{URL}/{release_tag(index, digest(index))}/{digest(index)}.tar.gz"
            assert f'<a href="{href}">' in provenance
        assert "it is not published yet" not in provenance
        assert "python -m canitrace.evidence verify" in provenance
        assert URL not in without[page].decode("utf-8")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://example.com", URL + "/"])
def test_site_refuses_a_doubtful_evidence_url(url: str) -> None:
    with pytest.raises(SiteError):
        build(RESULTS, url)
