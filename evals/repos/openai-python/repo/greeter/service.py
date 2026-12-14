"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Write a one-line welcome message for a new member of the team chat."


@dataclass(frozen=True)
class Welcome:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class Greeter:
    def __init__(self, client: Any, model: str) -> None:
        self._client = client
        self._model = model

    def welcome(self) -> Welcome:
        completion = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": PROMPT}],
        )
        usage = completion.usage
        return Welcome(
            text=(completion.choices[0].message.content or "").strip(),
            model=completion.model,
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
        )
