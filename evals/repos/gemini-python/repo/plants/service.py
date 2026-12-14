"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

from google.genai import types

PROMPT = "Give one practical tip for keeping a houseplant alive through winter."


@dataclass(frozen=True)
class Tip:
    text: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None


class Gardener:
    def __init__(self, client: Any, model: str, max_output_tokens: int) -> None:
        self._client = client
        self._model = model
        self._max_output_tokens = max_output_tokens

    def tip(self) -> Tip:
        response = self._client.models.generate_content(
            model=self._model,
            contents=PROMPT,
            config=types.GenerateContentConfig(max_output_tokens=self._max_output_tokens),
        )
        usage = response.usage_metadata
        return Tip(
            text=(response.text or "").strip(),
            model=response.model_version,
            input_tokens=usage.prompt_token_count if usage else None,
            output_tokens=usage.candidates_token_count if usage else None,
        )
