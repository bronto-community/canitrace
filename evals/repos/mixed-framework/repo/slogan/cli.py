"""Command line: prints the slogan and what it cost in tokens."""

import sys

import openai
from langchain_openai import ChatOpenAI

from slogan.config import Settings
from slogan.service import Coiner


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    chat_model = ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        max_retries=settings.max_retries,
        timeout=settings.timeout,
    )
    try:
        slogan = Coiner(chat_model).slogan()
    except openai.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(slogan.text)
    print(f"model={slogan.model} input_tokens={slogan.input_tokens} "
          f"output_tokens={slogan.output_tokens}")
    return 0
