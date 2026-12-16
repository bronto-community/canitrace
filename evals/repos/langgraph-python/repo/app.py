"""Entry point: print a headline for the bake sale flyer."""

import sys

from flyer.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
