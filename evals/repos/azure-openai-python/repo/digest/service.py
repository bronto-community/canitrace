"""The one model call this application makes."""

from dataclasses import dataclass
from typing import Any

PROMPT = "Rewrite this status in one plain sentence: the nightly export job finished with two skipped rows."


@dataclass(frozen=True)
class Digest:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None


class Digester:
    def __init__(self, client: Any, deployment: str) -> None:
        self._client = client
        self._deployment = deployment

    def digest(self) -> Digest:
        completion = self._client.chat.completions.create(
            model=self._deployment,
            messages=[{"role": "user", "content": PROMPT}],
        )
        usage = completion.usage
        return Digest(
            text=(completion.choices[0].message.content or "").strip(),
            model=completion.model,
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
        )
