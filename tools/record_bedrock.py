"""Record real Amazon Bedrock Converse responses for the mock's fidelity tests (ADR-0004, ADR-0022).

A maintainer runs this by hand with real AWS credentials; CI never does. For each scenario it
sends a request of the scenario's shape to Bedrock Runtime and writes the raw response body,
redacted, with its status and the names (never the values) of its headers, to
``tests/fixtures/bedrock/recorded/<scenario>.v<version>.json``.

    uv run python -m tools.record_bedrock --model amazon.nova-micro-v1:0 [--region us-east-1]

Credentials come from boto3's default chain (environment, ``~/.aws`` profiles, SSO, and so on;
``AWS_PROFILE`` picks a profile), so this tool handles no secret itself. The account needs access
to the model in the region. Each call is a few hundred tokens.

Redaction replaces generated text and error messages (which can name an account or a resource).
Response header values are not recorded: the request id is per call and the rest is
transport. The one exception is the exception name in ``x-amzn-ErrorType`` (the part before its
``:``), kept as ``error_type``, since the mock serves one. Review the files before committing
them.

Shapes per scenario:

- ``chat.basic``: one short user message.
- ``chat.cached``: a long, fixed system prompt followed by a cache point (above the model's
  minimum cacheable length) sent twice; the second response is recorded, so its usage shows
  tokens read from the cache. The subject sends no system prompt (its chat.cached request is
  chat.basic's); the long one is the recorder's, to make the cache work.
- ``chat.error``: a real throttling error cannot be provoked on demand without exhausting a
  quota, so this records the error response to a request for a model that does not exist. It has
  the same error shape: an ``x-amzn-ErrorType`` header and a body with only ``message``.
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# boto3 and botocore ship no type information; their values are typed Any where they enter.

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

Doc = dict[str, Any]

DEFAULT_REGION = "us-east-1"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "bedrock" / "recorded"
SCENARIOS = (("chat.basic", 1), ("chat.cached", 1), ("chat.error", 1))
REDACTED = "REDACTED"
MISSING_MODEL = "canitrace-model-that-does-not-exist"
MAX_TOKENS = 64
ERROR_TYPE_HEADER = "x-amzn-ErrorType"
_FILLER = "The quick brown fox jumps over the lazy dog while the mock keeps count. "


def redact(body: Doc) -> Doc:
    """A copy of a response body with generated text and error messages replaced."""
    out = copy.deepcopy(body)
    message = cast(Doc, out.get("output") or {}).get("message")
    for block in cast(list[Doc], (message or {}).get("content") or []):
        if isinstance(block.get("text"), str):
            block["text"] = REDACTED
        reasoning = block.get("reasoningContent")
        if isinstance(reasoning, dict):
            block["reasoningContent"] = {key: REDACTED for key in cast(Doc, reasoning)}
    if isinstance(out.get("message"), str):
        out["message"] = REDACTED
    return out


def request(scenario_id: str, model: str) -> Doc:
    """The Converse parameters a scenario's subject would send, aimed at a real model."""
    messages = [{"role": "user", "content": [{"text": "Reply with one short sentence."}]}]
    params: Doc = {
        "modelId": model,
        "messages": messages,
        "inferenceConfig": {"maxTokens": MAX_TOKENS},
    }
    if scenario_id == "chat.basic":
        return params
    if scenario_id == "chat.cached":
        return {**params, "system": [{"text": _FILLER * 400}, {"cachePoint": {"type": "default"}}]}
    if scenario_id == "chat.error":
        # A real 429 cannot be triggered on purpose. An unknown model gives a 400 with the same
        # error shape, which is what the comparison with the mock's 429 checks.
        return {**params, "modelId": MISSING_MODEL}
    raise ValueError(f"no request shape for {scenario_id}")


class _Capture:
    """Keeps the raw HTTP response of the last call, before botocore parses or raises."""

    def __init__(self) -> None:
        self.status = 0
        self.headers: list[str] = []
        self.error_type: str | None = None
        self.body = b""

    def __call__(self, http_response: Any, **_: Any) -> None:
        self.status = int(http_response.status_code)
        self.headers = sorted({str(name).lower() for name in http_response.headers})
        error_type = str(http_response.headers.get(ERROR_TYPE_HEADER) or "")
        self.error_type = error_type.split(":", 1)[0] or None
        self.body = bytes(http_response.content)


def _client(region: str, capture: _Capture) -> Any:
    import boto3
    from botocore.config import Config

    config = Config(retries={"mode": "standard", "total_max_attempts": 1}, read_timeout=60)
    client = boto3.client("bedrock-runtime", region_name=region, config=config)
    client.meta.events.register("after-call.bedrock-runtime.Converse", capture)
    return client


def _call(client: Any, capture: _Capture, params: Doc) -> tuple[int, list[str], Doc]:
    from botocore.exceptions import ClientError

    with contextlib.suppress(ClientError):  # the raw error response is what is recorded
        client.converse(**params)
    return capture.status, capture.headers, cast(Doc, json.loads(capture.body))


def record(scenario_id: str, version: int, model: str, client: Any, capture: _Capture) -> Doc:
    params = request(scenario_id, model)
    if scenario_id == "chat.cached":
        _call(client, capture, params)  # write the prompt cache
    status, headers, response = _call(client, capture, params)
    if status == 200 and response.get("stopReason") != "end_turn":
        print(
            f"record_bedrock: {scenario_id}: stopReason {response.get('stopReason')!r}; review it",
            file=sys.stderr,
        )
    return {
        "scenario": scenario_id,
        "version": version,
        "request": {
            "model": params["modelId"],
            "message_count": len(params["messages"]),
            **({"cache_point": True} if "system" in params else {}),
        },
        "status": status,
        "header_names": headers,
        **({"error_type": capture.error_type} if status != 200 else {}),
        "body": redact(response),
    }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    parser.add_argument("--model", required=True, help="a current model id to record")
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    import boto3

    if boto3.Session().get_credentials() is None:
        print("record_bedrock: no AWS credentials in boto3's default chain", file=sys.stderr)
        return 2
    capture = _Capture()
    client = _client(args.region, capture)
    args.out.mkdir(parents=True, exist_ok=True)
    for scenario_id, version in SCENARIOS:
        recording = record(scenario_id, version, args.model, client, capture)
        path = args.out / f"{scenario_id}.v{version}.json"
        text = json.dumps(recording, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"{path}: HTTP {recording['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
