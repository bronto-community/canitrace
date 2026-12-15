"""Entry point: print a tagline for the garden newsletter."""

import sys

from tagline.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
