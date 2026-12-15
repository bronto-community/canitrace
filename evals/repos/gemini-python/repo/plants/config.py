"""Settings, read from the environment.

The Google GenAI client reads GEMINI_API_KEY and GOOGLE_GEMINI_BASE_URL itself.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    model: str
    max_output_tokens: int
    attempts: int
    timeout_ms: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
            max_output_tokens=int(os.environ.get("GEMINI_MAX_OUTPUT_TOKENS", "64")),
            attempts=int(os.environ.get("GEMINI_ATTEMPTS", "1")),
            timeout_ms=int(float(os.environ.get("GEMINI_TIMEOUT", "30")) * 1000),
        )
