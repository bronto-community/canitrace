"""Settings, read from the environment.

CHAT_PROVIDER picks the SDK that answers: "openai" (default) or "anthropic". Each SDK reads its
own API key and base URL (OPENAI_API_KEY, OPENAI_BASE_URL, ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL).
"""

import os
from dataclasses import dataclass

PROVIDERS = ("openai", "anthropic")


@dataclass(frozen=True)
class Settings:
    provider: str
    openai_model: str
    anthropic_model: str
    max_retries: int
    timeout: float
    max_tokens: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            provider=os.environ.get("CHAT_PROVIDER", "openai"),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
            anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5"),
            max_retries=int(os.environ.get("CHAT_MAX_RETRIES", "0")),
            timeout=float(os.environ.get("CHAT_TIMEOUT", "30")),
            max_tokens=int(os.environ.get("CHAT_MAX_TOKENS", "64")),
        )
