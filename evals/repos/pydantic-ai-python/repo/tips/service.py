"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Give one practical tip for keeping a houseplant alive through the winter."


@dataclass(frozen=True)
class Tip:
    text: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None


class Gardener:
    def __init__(self, agent: Any) -> None:
        self._agent = agent

    def tip(self) -> Tip:
        result = self._agent.run_sync(PROMPT)
        response = result.response
        return Tip(
            text=str(result.output).strip(),
            model=response.model_name,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
