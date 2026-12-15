"""The one model call this application makes, inside its own span."""

from dataclasses import dataclass
from typing import Any

from opentelemetry import trace

PROMPT = "Write a one-line welcome message for a new volunteer at the community library."

tracer = trace.get_tracer("welcome")


@dataclass(frozen=True)
class Welcome:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class Welcomer:
    def __init__(self, client: Any, model: str) -> None:
        self._client = client
        self._model = model

    def welcome(self) -> Welcome:
        with tracer.start_as_current_span("welcome.compose"):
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
