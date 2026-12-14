"""Command line: prints the tip and what it cost in tokens."""

import sys

from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.settings import ModelSettings

from tips.config import Settings
from tips.service import Gardener


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    model_settings = ModelSettings(max_retries=settings.max_retries, timeout=settings.timeout)
    agent = Agent(OpenAIChatModel(settings.model, settings=model_settings))
    try:
        tip = Gardener(agent).tip()
    except ModelHTTPError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(tip.text)
    print(f"model={tip.model} input_tokens={tip.input_tokens} output_tokens={tip.output_tokens}")
    return 0
