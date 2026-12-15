"""Command line: prints the tip and what it cost in tokens."""

import sys

import anthropic

from standup.config import Settings
from standup.service import Coach


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    client = anthropic.Anthropic(max_retries=settings.max_retries, timeout=settings.timeout)
    try:
        tip = Coach(client, settings.model, settings.max_tokens).tip()
    except anthropic.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(tip.text)
    print(f"model={tip.model} input_tokens={tip.input_tokens} output_tokens={tip.output_tokens}")
    return 0
