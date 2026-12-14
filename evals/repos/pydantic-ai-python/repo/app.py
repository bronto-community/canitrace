"""Entry point: print a houseplant tip."""

import sys

from tips.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
