"""Pack, verify, fetch and upload the evidence behind committed results (ADR-0024).

    python -m canitrace.evidence pack measurements/openai-python/L3/chat.basic.v1/<run-id>

Verifies a run directory against its evidence index, scans it for secrets and details of this
machine, and stores it as ``<digest>.tar.gz`` in the local store (--store, ``evidence-store/``).
``python -m canitrace.results add`` does this for every repeat it adds.

    python -m canitrace.evidence collect measurements other/measurements

Packs every run under the given directories whose evidence a committed result names, and lists
the committed digests it found no run for (exit 1 if any).

    python -m canitrace.evidence verify evidence-store/<digest>.tar.gz

Re-hashes bundle files: the index against the file name, the manifest and every file against
the index.

    python -m canitrace.evidence fetch <digest> [--from github|github:OWNER/NAME|DIR]

Downloads the bundle of a committed result's repeat, verifies it, keeps it in the store and
writes the run to --out/<digest>/ (``evidence-runs/``), laid out as the runner left it, for
scoring again. The release is found from the committed evidence index (--results), or --tag.

    python -m canitrace.evidence upload [--repo OWNER/NAME] [--dry-run]

Uploads the local bundles of every committed result that are not yet release assets, creating
the ``evidence-YYYY-MM-DD[-<h>]`` release where needed. Every bundle is verified and scanned
first. Needs the GitHub CLI, signed in with write access.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from canitrace.evidence import (
    DEFAULT_RUNS,
    DEFAULT_STORE,
    SUFFIX,
    EvidenceError,
    GitHubStore,
    LocalStore,
    Wanted,
    committed,
    extract,
    find_runs,
    open_store,
    private,
    read_run,
    run_gh,
    unpack,
    upload_plan,
)
from canitrace.results import ResultsError, load_results


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.evidence",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("pack", help="store run directories as bundles")
    pack.add_argument("runs", nargs="+", type=Path, help="run directories")
    pack.add_argument("--store", type=Path, default=DEFAULT_STORE)
    collect = commands.add_parser("collect", help="pack the runs committed results name")
    collect.add_argument("dirs", nargs="+", type=Path, help="directories to search for runs")
    collect.add_argument("--results", type=Path, default=Path("results"))
    collect.add_argument("--store", type=Path, default=DEFAULT_STORE)
    verify = commands.add_parser("verify", help="re-hash bundle files")
    verify.add_argument("bundles", nargs="+", type=Path, help="<digest>.tar.gz files")
    fetch = commands.add_parser("fetch", help="download, verify and unpack bundles")
    fetch.add_argument("digests", nargs="+", help="evidence digests")
    fetch.add_argument(
        "--from", dest="source", default="github", help="github[:OWNER/NAME] or a directory"
    )
    fetch.add_argument("--results", type=Path, default=Path("results"))
    fetch.add_argument("--tag", help="the release, for a digest no committed result names")
    fetch.add_argument("--store", type=Path, default=DEFAULT_STORE)
    fetch.add_argument("--out", type=Path, default=DEFAULT_RUNS)
    upload = commands.add_parser("upload", help="upload committed results' bundles")
    upload.add_argument("--results", type=Path, default=Path("results"))
    upload.add_argument("--store", type=Path, default=DEFAULT_STORE)
    upload.add_argument("--repo", help="OWNER/NAME; default: the checkout's repository")
    upload.add_argument("--dry-run", action="store_true", help="only say what would be uploaded")
    return parser


def _pack(runs: Sequence[Path], store: LocalStore) -> None:
    for run in runs:
        bundle = private(read_run(run))
        print(f"{bundle.digest}  {store.put(bundle)}")


def _collect(args: argparse.Namespace) -> int:
    wanted = committed(load_results(args.results))
    runs = find_runs(args.dirs)
    store = LocalStore(args.store)
    absent = [w for w in wanted if w.digest not in runs]
    _pack([runs[w.digest] for w in wanted if w.digest in runs], store)
    for w in absent:
        print(f"no run found: {w.digest} ({w.where})", file=sys.stderr)
    print(f"{len(wanted) - len(absent)} of {len(wanted)} committed runs packed into {args.store}")
    return 1 if absent else 0


def _verify(bundles: Sequence[Path]) -> None:
    for path in bundles:
        evidence = path.name.removesuffix(SUFFIX)
        bundle = unpack(path.read_bytes(), evidence)
        print(f"{evidence}  verified, {len(bundle.files)} files")


def _fetch(args: argparse.Namespace) -> int:
    known = {w.digest: w for w in committed(load_results(args.results))}
    wanted: list[Wanted] = []
    for evidence in args.digests:
        if args.tag:
            wanted.append(Wanted(evidence, args.tag, evidence))
        elif evidence in known:
            wanted.append(known[evidence])
        else:
            raise EvidenceError([f"{evidence}: no committed result names it; give --tag"])
    cache = LocalStore(args.store)
    fetched = cache.fetch(wanted)
    rest = [w for w in wanted if w.digest not in fetched]
    if rest:
        fetched |= open_store(args.source).fetch(rest)
    failed = 0
    for w in wanted:
        data = fetched.get(w.digest)
        if data is None:
            print(f"canitrace: {w.digest} is not stored (release {w.tag})", file=sys.stderr)
            failed += 1
            continue
        bundle = unpack(data, w.digest)
        cache.put(bundle)
        print(extract(bundle, args.out))
    return 1 if failed else 0


def _upload(args: argparse.Namespace) -> int:
    wanted = committed(load_results(args.results))
    remote = GitHubStore(run_gh(args.repo))
    plan, problems = upload_plan(wanted, LocalStore(args.store), remote)
    if problems:
        raise EvidenceError(problems)
    if not plan:
        print(f"all {len(wanted)} committed runs' evidence is already stored")
    for tag, paths in sorted(plan.items()):
        print(f"{tag}: {len(paths)} bundles to upload")
        if not args.dry_run:
            remote.upload(tag, paths)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "pack":
            _pack(args.runs, LocalStore(args.store))
        elif args.command == "collect":
            return _collect(args)
        elif args.command == "verify":
            _verify(args.bundles)
        elif args.command == "fetch":
            return _fetch(args)
        else:
            return _upload(args)
    except (EvidenceError, ResultsError, OSError) as error:
        print(f"canitrace: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
