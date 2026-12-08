"""Read API keys for the recorder tools from the environment or a private key file.

The key file lives outside any checkout, so it works from every worktree and cannot be
committed: ``$CANITRACE_SECRETS_FILE`` if set, else
``${XDG_CONFIG_HOME:-~/.config}/canitrace/secrets.env``.
Set it up once:

    mkdir -p ~/.config/canitrace && touch ~/.config/canitrace/secrets.env \
        && chmod 600 ~/.config/canitrace/secrets.env

then add lines such as ``OPENAI_API_KEY=...`` (``KEY=value``; ``#`` comments, blank lines, an
optional ``export`` prefix and single or double quotes are accepted; no variable expansion).
A file readable by group or others is refused. Values are never printed or put in errors.
"""

from __future__ import annotations

import os
from pathlib import Path


class SecretsFileError(Exception):
    """The key file cannot be used. The message names the file, never a value."""


def secrets_path() -> Path:
    override = os.environ.get("CANITRACE_SECRETS_FILE")
    if override:
        return Path(override).expanduser()
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return base / "canitrace" / "secrets.env"


def parse(text: str) -> dict[str, str]:
    """``KEY=value`` lines to a dict; later lines win. Malformed lines are skipped."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[len("export") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def api_key(name: str) -> str | None:
    """The environment variable ``name``, else its value in the key file, else ``None``."""
    from_env = os.environ.get(name)
    if from_env:
        return from_env
    path = secrets_path()
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SecretsFileError(f"cannot read {path} for {name}: {exc.strerror}") from None
    if mode & 0o077:
        raise SecretsFileError(
            f"{path} holds {name} but is readable by others (mode {mode & 0o777:03o}); "
            f"run: chmod 600 {path}"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SecretsFileError(f"cannot read {path} for {name}: {type(exc).__name__}") from None
    return parse(text).get(name) or None
