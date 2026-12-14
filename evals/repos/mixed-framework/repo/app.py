"""Entry point: print a slogan for the tool library."""

import sys

from slogan.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
