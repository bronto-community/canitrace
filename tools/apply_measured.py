"""Take in what the measure workflow measured, and upload its evidence (ADR-0013, ADR-0024).

    gh run download <run-id> --name measured --dir measured
    uv run python -m tools.apply_measured measured [--dry-run] [--no-upload]

The ``measured`` artifact of ``.github/workflows/measure.yml`` holds, laid out like the
checkout, ``results/<subject>/<layer>/<scenario>.v<N>/``, the goldens
``tests/fixtures/golden/measure/<subject>.json`` and ``evidence-store/<digest>.tar.gz``, the
evidence of every repeat, packed and privacy-scanned on the runner. This tool checks the
artifact first and changes nothing if any of it fails: every result entry must load, and every
repeat's bundle must be there and verify against the digest its result names. Then it replaces
each measured entry in ``results/``, copies the goldens and the bundles (into the local evidence
store, ``evidence-store/``), loads the whole results tree, and runs
``python -m canitrace.evidence upload``, which scans every bundle again and uploads those not yet
stored. Uploading is the maintainer's step (it needs write access); CI never uploads. Then
review the diff and open the pull request. Exits 0 on success, 1 otherwise.
"""

import argparse
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from canitrace.evidence import DEFAULT_STORE, EvidenceError, bundle_name, committed, unpack
from canitrace.evidence import __main__ as evidence_cli
from canitrace.results import ResultsError, load_results

RESULTS = Path("results")
GOLDENS = Path("tests", "fixtures", "golden", "measure")
STORE = DEFAULT_STORE


@dataclass(frozen=True)
class Applied:
    entries: list[Path]
    goldens: list[Path]
    bundles: int


def check(artifact: Path) -> None:
    """Refuses an artifact whose entries do not load or whose evidence is missing or wrong."""
    entries = load_results(artifact / RESULTS)
    if not entries:
        raise ResultsError([f"{artifact / RESULTS} holds no results"])
    problems: list[str] = []
    for wanted in committed(entries):
        bundle = artifact / STORE / bundle_name(wanted.digest)
        if not bundle.is_file():
            problems.append(f"no evidence bundle for {wanted.where}")
            continue
        try:
            unpack(bundle.read_bytes(), wanted.digest)
        except EvidenceError as error:
            problems.append(f"{bundle}: {error}")
    if problems:
        raise EvidenceError(problems)


def apply(artifact: Path, root: Path) -> Applied:
    """Check the artifact, then place its results, goldens and bundles under ``root``."""
    check(artifact)
    entries: list[Path] = []
    for entry in load_results(artifact / RESULTS):
        target = root / RESULTS / entry.directory.relative_to(artifact / RESULTS)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(entry.directory, target)
        entries.append(target)
    goldens: list[Path] = []
    for golden in sorted((artifact / GOLDENS).glob("*.json")):
        target = root / GOLDENS / golden.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(golden, target)
        goldens.append(target)
    (root / STORE).mkdir(parents=True, exist_ok=True)
    bundles = sorted((artifact / STORE).glob("*.tar.gz"))
    for bundle in bundles:
        shutil.copyfile(bundle, root / STORE / bundle.name)
    load_results(root / RESULTS)
    return Applied(entries, goldens, len(bundles))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.apply_measured", description=__doc__)
    parser.add_argument("artifact", type=Path, help="the downloaded `measured` artifact")
    parser.add_argument("--root", type=Path, default=Path(), help="the checkout")
    parser.add_argument("--repo", help="OWNER/NAME for the upload; default: the checkout's")
    parser.add_argument("--dry-run", action="store_true", help="only say what would be uploaded")
    parser.add_argument("--no-upload", action="store_true", help="place the files, upload nothing")
    args = parser.parse_args(argv)
    try:
        applied = apply(args.artifact, args.root)
    except (EvidenceError, ResultsError, OSError) as error:
        print(f"canitrace: {error}", file=sys.stderr)
        return 1
    print(
        f"{len(applied.entries)} results, {len(applied.goldens)} goldens and "
        f"{applied.bundles} evidence bundles placed"
    )
    if args.no_upload:
        return 0
    return evidence_cli.main(
        [
            "upload",
            f"--results={args.root / RESULTS}",
            f"--store={args.root / STORE}",
            *([f"--repo={args.repo}"] if args.repo else []),
            *(["--dry-run"] if args.dry_run else []),
        ]
    )


if __name__ == "__main__":
    sys.exit(main())
