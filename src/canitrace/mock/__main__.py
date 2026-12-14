"""Run the mock for one scenario (ADR-0011).

    python -m canitrace.mock --scenario chat.basic --version 1 [--api API] --journal PATH \
        --ready-file PATH

The API is the provider protocol to speak (ADR-0018), openai.chat_completions by default.

When it listens, it writes the ready file atomically: JSON with the base ``url``, the
``script_sha256`` for the run manifest and the ``mock_version``. It stops cleanly on SIGTERM or
SIGINT.

``--calls N`` answers up to N model calls instead of the scenario's count. Only the eval's phase A
uses it (ADR-0030): a coding agent may run the application several times to check its work, as
against a local mock on a developer's machine. Measurements never pass it.
"""

import argparse
import json
import os
import signal
import sys
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path
from types import FrameType

import canitrace
from canitrace.mock.openai_chat import script_sha256
from canitrace.mock.server import MockServer
from canitrace.rubric import DEFAULT_API, load_scenario


def write_atomically(path: Path, data: bytes) -> None:
    """Write to a temporary file next to ``path``, then rename it into place."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m canitrace.mock", description=__doc__)
    parser.add_argument("--scenario", required=True, help="scenario id, e.g. chat.basic")
    parser.add_argument("--version", required=True, type=int, help="scenario version")
    parser.add_argument("--api", default=DEFAULT_API, help=f"provider API, default {DEFAULT_API}")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=0, type=int, help="0 picks a free port")
    parser.add_argument("--journal", required=True, type=Path, help="journal file (appended)")
    parser.add_argument("--ready-file", type=Path, help="written once the mock listens")
    parser.add_argument("--calls", type=int, help="answer up to this many calls (eval phase A)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    scenario = load_scenario(args.scenario, args.version, args.api)
    if args.calls is not None:
        if args.calls < 1:
            print(f"--calls must be at least 1, not {args.calls}", file=sys.stderr)
            return 2
        scenario = {**scenario, "truth": {**scenario["truth"], "calls": args.calls}}
    with (
        args.journal.open("ab") as journal,
        MockServer(scenario, journal, args.host, args.port) as server,
    ):

        def stop(signum: int, frame: FrameType | None) -> None:
            # shutdown() waits for serve_forever to return, so it must run on another thread.
            # Raising from the handler instead could land inside socketserver's request
            # dispatch, which catches it and prints a traceback.
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        if args.ready_file is not None:
            ready = {
                "url": server.url,
                "script_sha256": script_sha256(scenario),
                "mock_version": canitrace.__version__,
            }
            write_atomically(args.ready_file, json.dumps(ready, sort_keys=True).encode() + b"\n")
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
