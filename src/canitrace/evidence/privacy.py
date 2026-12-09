"""Evidence must carry no secrets and nothing about the machine that measured (ADR-0024).

Runs are sealed (ADR-0012): the subject gets dummy keys, the mock journal keeps request header
names but never their values, and the containers have fixed host names (``subject``, ``mock``,
``obi``). This scan is the gate that proves it for every bundle before it is stored or uploaded.
It looks for secret-shaped strings, home directories, and this machine's host name, user name,
home directory and the values of its secret-looking environment variables.

Findings name the file, what was found and where, never the matched text, so a report cannot
leak what it found.
"""

import getpass
import os
import re
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from canitrace.runner.plan import (
    DUMMY_API_KEY,
    DUMMY_AWS_ACCESS_KEY_ID,
    DUMMY_AWS_SECRET_ACCESS_KEY,
)

DUMMY_VALUES = (DUMMY_API_KEY, DUMMY_AWS_ACCESS_KEY_ID, DUMMY_AWS_SECRET_ACCESS_KEY)
"""The fake credentials every run is given; evidence may contain them."""

SANDBOX_NAMES = frozenset({"subject", "mock", "obi", "localhost", "root", "runner", "nobody"})
"""Host and user names inside the sandbox, or too common to mean anything."""

SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|SESSION", re.I)
MIN_NEEDLE = 4
MIN_SECRET = 8

PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("a private key", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a GitHub token", re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{22,}")),
    ("an AWS access key id", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Google API key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}")),
    ("an API key (sk-...)", re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}")),
    ("a Slack token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a JSON web token", re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.")),
    ("a bearer token", re.compile(rb"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")),
    ("a home directory", re.compile(rb"/Users/[^/\s\"']+|[A-Za-z]:\\+Users\\+[^\\\s\"']+")),
)


@dataclass(frozen=True)
class Machine:
    """What identifies the machine that packs evidence."""

    hostname: str
    user: str
    home: str
    secrets: tuple[str, ...]
    """Values of environment variables whose names look secret."""

    @classmethod
    def current(cls) -> "Machine":
        try:
            user = getpass.getuser()
        except (OSError, KeyError):
            user = ""
        secrets = tuple(
            sorted(
                {
                    value
                    for name, value in os.environ.items()
                    if SECRET_ENV.search(name)
                    and len(value) >= MIN_SECRET
                    and value not in DUMMY_VALUES
                }
            )
        )
        return cls(socket.gethostname(), user, str(Path.home()), secrets)


def _word(text: str) -> re.Pattern[bytes]:
    escaped = re.escape(text.encode("utf-8"))
    return re.compile(rb"(?<![A-Za-z0-9])" + escaped + rb"(?![A-Za-z0-9])", re.I)


def _machine_patterns(machine: Machine) -> list[tuple[str, re.Pattern[bytes]]]:
    patterns: list[tuple[str, re.Pattern[bytes]]] = []
    names = {machine.hostname, machine.hostname.split(".", 1)[0]}
    for name in sorted(names):
        if len(name) >= MIN_NEEDLE and name.lower() not in SANDBOX_NAMES:
            patterns.append(("this machine's host name", _word(name)))
    if len(machine.user) >= MIN_NEEDLE and machine.user.lower() not in SANDBOX_NAMES:
        patterns.append(("this machine's user name", _word(machine.user)))
    if len(machine.home) > 1:
        patterns.append(
            ("this machine's home directory", re.compile(re.escape(machine.home.encode())))
        )
    for value in machine.secrets:
        patterns.append(
            ("the value of a secret environment variable", re.compile(re.escape(value.encode())))
        )
    return patterns


def findings(files: Mapping[str, bytes], machine: Machine | None = None) -> list[str]:
    """What in ``files`` (path to content) must not be stored, one line per kind and file."""
    patterns = [*PATTERNS, *_machine_patterns(machine or Machine.current())]
    found: list[str] = []
    for path, data in sorted(files.items()):
        for dummy in DUMMY_VALUES:
            data = data.replace(dummy.encode(), b"\0" * len(dummy))  # offsets stay true
        for label, pattern in patterns:
            match = pattern.search(data)
            if match:
                found.append(f"{path}: {label} at byte {match.start()}")
    return found
