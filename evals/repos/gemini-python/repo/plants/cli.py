"""Command line: prints the tip and what it cost in tokens."""

import sys

from google import genai
from google.genai import errors, types

from plants.config import Settings
from plants.service import Gardener


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    options = types.HttpOptions(
        retry_options=types.HttpRetryOptions(attempts=settings.attempts),
        timeout=settings.timeout_ms,
    )
    client = genai.Client(http_options=options)
    try:
        tip = Gardener(client, settings.model, settings.max_output_tokens).tip()
    except errors.APIError as error:
        print(f"error: the model API answered {error.code}", file=sys.stderr)
        return 1
    finally:
        client.close()
    print(tip.text)
    print(f"model={tip.model} input_tokens={tip.input_tokens} output_tokens={tip.output_tokens}")
    return 0
