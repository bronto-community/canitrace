"""Command line: prints the caption and what it cost in tokens."""

import sys

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from captions.config import Settings
from captions.service import Captioner


def main(argv: list[str]) -> int:
    settings = Settings.from_env()
    config = Config(
        retries={"mode": "standard", "total_max_attempts": settings.max_attempts},
        connect_timeout=10,
        read_timeout=settings.read_timeout,
    )
    client = boto3.client("bedrock-runtime", config=config)
    try:
        caption = Captioner(client, settings.model_id, settings.max_tokens).caption()
    except ClientError as error:
        status = error.response["ResponseMetadata"]["HTTPStatusCode"]
        print(f"error: the model API answered {status}", file=sys.stderr)
        return 1
    except BotoCoreError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(caption.text)
    print(f"model={caption.model_id} input_tokens={caption.input_tokens} "
          f"output_tokens={caption.output_tokens}")
    return 0
