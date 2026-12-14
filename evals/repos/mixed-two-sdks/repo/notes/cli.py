"""Command line: prints the note and what it cost in tokens."""

import sys

import anthropic
import openai

from notes.config import PROVIDERS, Settings
from notes.service import AnthropicNotes, OpenAINotes


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    if settings.provider == "openai":
        client = openai.OpenAI(max_retries=settings.max_retries, timeout=settings.timeout)
        notes = OpenAINotes(client, settings.openai_model)
    elif settings.provider == "anthropic":
        client = anthropic.Anthropic(max_retries=settings.max_retries, timeout=settings.timeout)
        notes = AnthropicNotes(client, settings.anthropic_model, settings.max_tokens)
    else:
        print(f"error: CHAT_PROVIDER must be one of {', '.join(PROVIDERS)}", file=sys.stderr)
        return 2
    try:
        note = notes.note()
    except (openai.APIStatusError, anthropic.APIStatusError) as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(note.text)
    print(f"model={note.model} input_tokens={note.input_tokens} output_tokens={note.output_tokens}")
    return 0
