"""Settings, read from the environment.

The Anthropic client reads ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL itself.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    model: str
    max_tokens: int
    max_retries: int
    timeout: float

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5"),
            max_tokens=int(os.environ.get("ANTHROPIC_MAX_TOKENS", "64")),
            max_retries=int(os.environ.get("ANTHROPIC_MAX_RETRIES", "0")),
            timeout=float(os.environ.get("ANTHROPIC_TIMEOUT", "30")),
        )
