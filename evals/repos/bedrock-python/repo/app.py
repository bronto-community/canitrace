"""Entry point: print a photo caption."""

import sys

from captions.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
