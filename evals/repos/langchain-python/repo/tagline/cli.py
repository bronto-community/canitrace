"""Command line: prints the tagline and what it cost in tokens."""

import sys

import openai
from langchain_openai import ChatOpenAI

from tagline.config import Settings
from tagline.service import Writer


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    chat_model = ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        max_retries=settings.max_retries,
        timeout=settings.timeout,
    )
    try:
        tagline = Writer(chat_model).tagline()
    except openai.APIStatusError as error:
        print(f"error: the model API answered {error.status_code}", file=sys.stderr)
        return 1
    print(tagline.text)
    print(f"model={tagline.model} input_tokens={tagline.input_tokens} "
          f"output_tokens={tagline.output_tokens}")
    return 0
