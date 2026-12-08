"""tools/secrets_file.py: key lookup from the environment or a private key file."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools import secrets_file
from tools.secrets_file import SecretsFileError, api_key

SECRET = "sk-test-SECRETVALUE"  # noqa: S105


@pytest.fixture
def keyfile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "secrets.env"
    monkeypatch.setenv("CANITRACE_SECRETS_FILE", str(path))
    monkeypatch.delenv("DEMO_API_KEY", raising=False)
    return path


def write(path: Path, text: str, mode: int = 0o600) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def test_env_wins(keyfile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(keyfile, "DEMO_API_KEY=from-file\n")
    monkeypatch.setenv("DEMO_API_KEY", "from-env")
    assert api_key("DEMO_API_KEY") == "from-env"


@pytest.mark.parametrize(
    "line",
    [
        f"DEMO_API_KEY={SECRET}",
        f"export DEMO_API_KEY={SECRET}",
        f'DEMO_API_KEY="{SECRET}"',
        f"DEMO_API_KEY='{SECRET}'",
        f"  DEMO_API_KEY = {SECRET}  ",
    ],
)
def test_parses_forms(keyfile: Path, line: str) -> None:
    write(keyfile, f"# comment\n\nOTHER=x\n{line}\n")
    assert api_key("DEMO_API_KEY") == SECRET


def test_no_expansion(keyfile: Path) -> None:
    write(keyfile, "DEMO_API_KEY=$HOME/${X}\n")
    assert api_key("DEMO_API_KEY") == "$HOME/${X}"


def test_absent_key_and_comment(keyfile: Path) -> None:
    write(keyfile, "# DEMO_API_KEY=commented\nOTHER=1\n")
    assert api_key("DEMO_API_KEY") is None


def test_missing_file(keyfile: Path) -> None:
    assert api_key("DEMO_API_KEY") is None


def test_default_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CANITRACE_SECRETS_FILE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert secrets_file.secrets_path() == tmp_path / "canitrace" / "secrets.env"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert secrets_file.secrets_path() == tmp_path / ".config" / "canitrace" / "secrets.env"


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_permissive_mode_refused_without_leaking(keyfile: Path, mode: int) -> None:
    write(keyfile, f"DEMO_API_KEY={SECRET}\n", mode)
    with pytest.raises(SecretsFileError) as info:
        api_key("DEMO_API_KEY")
    message = str(info.value)
    assert f"chmod 600 {keyfile}" in message
    assert "DEMO_API_KEY" in message
    assert SECRET not in message


def test_unreadable_error_has_no_value(keyfile: Path) -> None:
    write(keyfile, f"DEMO_API_KEY={SECRET}\n", 0o000)
    try:
        with pytest.raises(SecretsFileError) as info:
            api_key("DEMO_API_KEY")
        assert SECRET not in str(info.value)
    finally:
        keyfile.chmod(0o600)
