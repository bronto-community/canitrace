"""Entry point: print a welcome line for a new library volunteer."""

import sys

from welcome.cli import main
from welcome.telemetry import setup

if __name__ == "__main__":
    provider = setup()
    try:
        code = main(sys.argv[1:])
    finally:
        provider.shutdown()
    sys.exit(code)
