"""Command line: prints the welcome message and what it cost in tokens."""

import sys

import openai

from welcome.config import Settings
from welcome.service import Welcomer


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    client = openai.OpenAI(max_retries=settings.max_retries, timeout=settings.timeout)
    try:
        welcome = Welcomer(client, settings.model).welcome()
    except openai.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(welcome.text)
    print(f"model={welcome.model} input_tokens={welcome.input_tokens} "
          f"output_tokens={welcome.output_tokens}")
    return 0
