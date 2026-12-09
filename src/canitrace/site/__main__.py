"""Build the static site from the committed results (ADR-0014).

    python -m canitrace.site --results results --out site \
        [--evidence-url https://github.com/OWNER/NAME/releases/download]

Reads only the results tree and the packaged rubric and scenarios it names. Replaces an earlier
build in --out but refuses to touch a non-empty directory that holds no built site. Prints the
path of index.html. With --evidence-url, each evidence digest links to its bundle, a release
asset (ADR-0024). Exits 0 when the site was written, 1 otherwise.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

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
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        write(build(args.results, args.evidence_url), args.out)
    except (DocumentError, ResultsError, SiteError, OSError) as error:
        print(f"canitrace: building the site failed: {error}", file=sys.stderr)
        return 1
    print((args.out / INDEX_PAGE).resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
