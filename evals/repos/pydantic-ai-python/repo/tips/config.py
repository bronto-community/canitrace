"""Settings, read from the environment.

The OpenAI provider reads OPENAI_API_KEY and OPENAI_BASE_URL itself.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    model: str
    max_retries: int
    timeout: float

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
            max_retries=int(os.environ.get("OPENAI_MAX_RETRIES", "0")),
            timeout=float(os.environ.get("OPENAI_TIMEOUT", "30")),
        )
