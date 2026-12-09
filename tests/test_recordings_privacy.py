"""Recorded real responses carry nothing that identifies an account, a project or a person
(ADR-0004).

The recorders redact at record time; this checks every committed recording, whichever provider
and recorder it came from, for what a redaction could miss: AWS account ids and ARNs, Google
project numbers and resource names, access key ids and API keys, email addresses and IP
addresses.
"""

import json
import re
from pathlib import Path

import pytest

from tools import (
    record_anthropic,
    record_azure_openai,
    record_bedrock,
    record_gemini,
    record_openai,
)

FIXTURES = Path(__file__).parent / "fixtures"
RECORDINGS = sorted(FIXTURES.glob("*/recorded/*.json"))
FORBIDDEN = {
    # AWS account ids and Google project numbers are 12 digits; 10 to 13 covers both and
    # older Google project numbers, and no token count of a recording comes near it.
    "account id or project number": re.compile(r"(?<!\d)\d{10,13}(?!\d)"),
    "ARN": re.compile(r"\barn:", re.IGNORECASE),
    "Google resource name": re.compile(r"\bprojects/", re.IGNORECASE),
    "AWS access key id": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    "OpenAI or Anthropic key": re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    "email address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "IPv4 address": re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
}
RECORDERS = {
    "anthropic": record_anthropic,
    "azure-openai": record_azure_openai,
    "bedrock": record_bedrock,
    "gemini": record_gemini,
    "openai": record_openai,
}


def test_there_are_recordings() -> None:
    assert {path.parents[1].name for path in RECORDINGS} >= {"bedrock", "gemini"}


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: f"{p.parents[1].name}/{p.name}")
def test_recording_identifies_no_account_or_person(path: Path) -> None:
    text = path.read_text("utf-8")
    found = {name: pattern.findall(text) for name, pattern in FORBIDDEN.items()}
    assert {name: hits for name, hits in found.items() if hits} == {}


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: f"{p.parents[1].name}/{p.name}")
def test_recording_is_redacted_by_its_recorder(path: Path) -> None:
    # Redacting a committed recording again changes nothing: it went through the current redact.
    recorder = RECORDERS[path.parents[1].name]
    body = json.loads(path.read_text("utf-8"))["body"]
    assert recorder.redact(body) == body


def test_the_check_catches_identifying_values() -> None:
    sample = (
        '{"message": "User: arn:aws:iam::123456789012:user/someone is not authorized", '
        '"detail": "projects/987654321098 from 192.0.2.10, contact someone@example.com"}'
    )
    found = {name for name, pattern in FORBIDDEN.items() if pattern.search(sample)}
    assert found == {
        "account id or project number",
        "ARN",
        "Google resource name",
        "email address",
        "IPv4 address",
    }
