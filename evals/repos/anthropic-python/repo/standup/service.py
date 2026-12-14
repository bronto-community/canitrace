"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Summarise in one sentence why a daily standup should stay under ten minutes."


@dataclass(frozen=True)
class Tip:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class Coach:
    def __init__(self, client: Any, model: str, max_tokens: int) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens

    def tip(self) -> Tip:
        message = self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            messages=[{"role": "user", "content": PROMPT}],
        )
        text = "".join(block.text for block in message.content if block.type == "text")
        return Tip(
            text=text.strip(),
            model=message.model,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
        )
