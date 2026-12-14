"""Settings, read from the environment.

The OpenAI client underneath reads OPENAI_API_KEY itself.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    model: str
    base_url: str | None
    max_retries: int
    timeout: float

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
            base_url=os.environ.get("OPENAI_BASE_URL") or None,
            max_retries=int(os.environ.get("OPENAI_MAX_RETRIES", "0")),
            timeout=float(os.environ.get("OPENAI_TIMEOUT", "30")),
        )
