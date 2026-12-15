"""Settings, read from the environment.

boto3 reads the credentials, AWS_DEFAULT_REGION and AWS_ENDPOINT_URL_BEDROCK_RUNTIME itself.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    model_id: str
    max_tokens: int
    max_attempts: int
    read_timeout: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model_id=os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0"),
            max_tokens=int(os.environ.get("BEDROCK_MAX_TOKENS", "64")),
            max_attempts=int(os.environ.get("BEDROCK_MAX_ATTEMPTS", "1")),
            read_timeout=int(os.environ.get("BEDROCK_READ_TIMEOUT", "30")),
        )
