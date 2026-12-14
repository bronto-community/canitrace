"""The one model call this application makes, with either SDK."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Write a one-sentence good-morning note for a neighbourhood book club."


@dataclass(frozen=True)
class Note:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class OpenAINotes:
    def __init__(self, client: Any, model: str) -> None:
        self._client = client
        self._model = model

    def note(self) -> Note:
        completion = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": PROMPT}],
        )
        usage = completion.usage
        return Note(
            text=(completion.choices[0].message.content or "").strip(),
            model=completion.model,
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
        )


class AnthropicNotes:
    def __init__(self, client: Any, model: str, max_tokens: int) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens

    def note(self) -> Note:
        message = self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            messages=[{"role": "user", "content": PROMPT}],
        )
        text = "".join(block.text for block in message.content if block.type == "text")
        return Note(
            text=text.strip(),
            model=message.model,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
        )
