"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Write a short caption for a photo of a lighthouse at dawn."


@dataclass(frozen=True)
class Caption:
    text: str
    model_id: str
    input_tokens: int
    output_tokens: int


class Captioner:
    def __init__(self, client: Any, model_id: str, max_tokens: int) -> None:
        self._client = client
        self._model_id = model_id
        self._max_tokens = max_tokens

    def caption(self) -> Caption:
        response = self._client.converse(
            modelId=self._model_id,
            messages=[{"role": "user", "content": [{"text": PROMPT}]}],
            inferenceConfig={"maxTokens": self._max_tokens},
        )
        parts = response["output"]["message"]["content"]
        usage = response["usage"]
        return Caption(
            text="".join(part.get("text", "") for part in parts).strip(),
            model_id=self._model_id,
            input_tokens=usage["inputTokens"],
            output_tokens=usage["outputTokens"],
        )
