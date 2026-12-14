"""Entry point: print a good-morning note for the book club."""

import sys

from notes.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
