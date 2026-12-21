"""Build the static site from the committed results (ADR-0014, ADR-0027).

    python -m canitrace.site --results results --out site \
        [--evidence-url https://github.com/OWNER/NAME/releases/download] \
        [--base-url https://OWNER.github.io/NAME] [--catalogue subjects] [--as-of YYYY-MM-DD]

Reads only the results tree, the packaged rubric and scenarios it names, and the catalogue
entries of its subjects, which must match the results' manifests. Replaces an earlier
build in --out but refuses to touch a non-empty directory that holds no built site. Prints the
path of index.html. With --evidence-url, each evidence digest links to its bundle, a release
asset (ADR-0024). With --base-url, the start page's prompt for a coding agent, llms.txt and
instrument.md link under it; without it, they link relative to the site root. --as-of is the
date subject pages are marked stale against (ADR-0035), such as the commit's date; without it,
the newest run's date in the results. The api/v1 documents never depend on it. Exits 0 when
the site was written, 1 otherwise.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from canitrace.catalogue import CATALOGUE_DIR, CatalogueError
from canitrace.documents import DocumentError
from canitrace.results import ResultsError
from canitrace.site import SiteError, build, write
from canitrace.site.pages import INDEX_PAGE


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m canitrace.site",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--results", type=Path, default=Path("results"), help="results tree")
    parser.add_argument("--out", type=Path, default=Path("site"), help="output directory")
    parser.add_argument("--evidence-url", help="where evidence bundles are downloaded from")
    parser.add_argument("--base-url", help="where the site is served, without a final /")
    parser.add_argument(
        "--catalogue", type=Path, default=CATALOGUE_DIR, help="subject catalogue directory"
    )
    parser.add_argument("--as-of", help="the date pages are marked stale against, YYYY-MM-DD")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        files = build(
            args.results,
            args.evidence_url,
            catalogue=args.catalogue,
            base_url=args.base_url,
            as_of=args.as_of,
        )
        write(files, args.out)
    except (CatalogueError, DocumentError, ResultsError, SiteError, OSError) as error:
        print(f"canitrace: building the site failed: {error}", file=sys.stderr)
        return 1
    print((args.out / INDEX_PAGE).resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
