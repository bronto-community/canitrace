"""Entry point: print a one-sentence standup tip."""

import sys

from standup.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
