"""Settings, read from the environment, as Azure OpenAI's samples read them."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    endpoint: str
    api_key: str
    deployment: str
    max_retries: int
    timeout: float

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            endpoint=os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/"),
            api_key=os.environ["AZURE_OPENAI_API_KEY"],
            deployment=os.environ.get("AZURE_OPENAI_DEPLOYMENT", "gpt-5-mini"),
            max_retries=int(os.environ.get("AZURE_OPENAI_MAX_RETRIES", "0")),
            timeout=float(os.environ.get("AZURE_OPENAI_TIMEOUT", "30")),
        )

    @property
    def base_url(self) -> str:
        return f"{self.endpoint}/openai/v1/"
