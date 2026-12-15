"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Suggest a short slogan for a neighbourhood tool library."


@dataclass(frozen=True)
class Slogan:
    text: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None


class Coiner:
    def __init__(self, chat_model: Any) -> None:
        self._chat_model = chat_model

    def slogan(self) -> Slogan:
        message = self._chat_model.invoke([("user", PROMPT)])
        usage = message.usage_metadata or {}
        return Slogan(
            text=str(message.content).strip(),
            model=message.response_metadata.get("model_name"),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )
