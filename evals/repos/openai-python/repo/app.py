"""Entry point: print a welcome line for the team chat."""

import sys

from greeter.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
