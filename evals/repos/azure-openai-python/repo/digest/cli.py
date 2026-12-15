"""Command line: prints the digest and what it cost in tokens."""

import sys

import openai

from digest.config import Settings
from digest.service import Digester


def main(argv: list[str]) -> int:
    try:
        settings = Settings.from_env()
    except KeyError as missing:
        print(f"error: {missing.args[0]} is not set", file=sys.stderr)
        return 2
    client = openai.OpenAI(
        base_url=settings.base_url,
        api_key=settings.api_key,
        max_retries=settings.max_retries,
        timeout=settings.timeout,
    )
    try:
        with client:
            result = Digester(client, settings.deployment).digest()
    except openai.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(result.text)
    print(f"model={result.model} input_tokens={result.input_tokens} "
          f"output_tokens={result.output_tokens}")
    return 0
