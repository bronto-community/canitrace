"""Command line: prints the headline and what it cost in tokens."""

import sys

import openai
from langchain_openai import ChatOpenAI

from flyer.config import Settings
from flyer.workflow import headline


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    chat_model = ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        max_retries=settings.max_retries,
        timeout=settings.timeout,
    )
    try:
        result = headline(chat_model)
    except openai.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(result.text)
    print(f"model={result.model} input_tokens={result.input_tokens} "
          f"output_tokens={result.output_tokens}")
    return 0
