"""Record real Anthropic Messages responses for the mock's fidelity tests (ADR-0004, ADR-0018).

A maintainer runs this by hand with a real API key; CI never does. For each scenario it sends a
request of the scenario's shape to the real API and writes the response, redacted, to
``tests/fixtures/anthropic/recorded/<scenario>.v<version>.json``.

    ANTHROPIC_API_KEY=... uv run python tools/record_anthropic.py --model <a current model>

Redaction replaces the message id, the request id, generated text and error messages (which can
name an organisation). Response headers are not recorded. Review the files before committing them.

Shapes per scenario:

- ``chat.basic``: one short user message.
- ``chat.cached``: a long, fixed system prompt marked for caching (above the model's minimum
  cacheable length) sent twice; the second response is recorded, so its usage shows tokens read
  from the cache.
- ``chat.error``: a real HTTP 429 cannot be provoked on demand, so this records the error
  response to a request for a model that does not exist. It has the same error body shape.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

Doc = dict[str, Any]

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "anthropic" / "recorded"
SCENARIOS = (("chat.basic", 1), ("chat.cached", 1), ("chat.error", 1))
REDACTED = "REDACTED"
MISSING_MODEL = "canitrace-model-that-does-not-exist"
MAX_TOKENS = 64
_FILLER = "The quick brown fox jumps over the lazy dog while the mock keeps count. "


def redact(body: Doc) -> Doc:
    """A copy of a response body with ids, generated text and error messages replaced."""
    out = copy.deepcopy(body)
    if "id" in out:
        out["id"] = f"msg_{REDACTED}"
    if isinstance(out.get("request_id"), str):
        out["request_id"] = f"req_{REDACTED}"
    for block in cast(list[Doc], out.get("content") or []):
        if isinstance(block.get("text"), str):
            block["text"] = REDACTED
    error = out.get("error")
    if isinstance(error, dict) and isinstance(cast(Doc, error).get("message"), str):
        cast(Doc, error)["message"] = REDACTED
    return out


def request_body(scenario_id: str, model: str) -> Doc:
    """The request a scenario's subject would send, aimed at a real model."""
    messages = [{"role": "user", "content": "Reply with one short sentence."}]
    if scenario_id == "chat.basic":
        return {"model": model, "max_tokens": MAX_TOKENS, "messages": messages}
    if scenario_id == "chat.cached":
        system = [{"type": "text", "text": _FILLER * 400, "cache_control": {"type": "ephemeral"}}]
        return {"model": model, "max_tokens": MAX_TOKENS, "system": system, "messages": messages}
    if scenario_id == "chat.error":
        # A real 429 cannot be triggered on purpose. An unknown model gives a 404 with the same
        # error envelope, which is what the comparison with the mock's 429 checks.
        return {"model": MISSING_MODEL, "max_tokens": MAX_TOKENS, "messages": messages}
    raise ValueError(f"no request shape for {scenario_id}")


def _post(base_url: str, api_key: str, body: Doc) -> tuple[int, Doc]:
    request = urllib.request.Request(  # noqa: S310 (the URL is the maintainer's own argument)
        f"{base_url.rstrip('/')}/v1/messages",
        data=json.dumps(body).encode(),
        headers={
            "x-api-key": api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, cast(Doc, json.loads(response.read()))
    except urllib.error.HTTPError as e:
        return e.code, cast(Doc, json.loads(e.read()))


def record(scenario_id: str, version: int, model: str, base_url: str, api_key: str) -> Doc:
    body = request_body(scenario_id, model)
    if scenario_id == "chat.cached":
        _post(base_url, api_key, body)  # write the prompt cache
    status, response = _post(base_url, api_key, body)
    return {
        "scenario": scenario_id,
        "version": version,
        "request": {"model": body["model"], "message_count": len(body["messages"])},
        "status": status,
        "body": redact(response),
    }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    parser.add_argument("--model", required=True, help="a current model to record")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("record_anthropic: set ANTHROPIC_API_KEY", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    for scenario_id, version in SCENARIOS:
        recording = record(scenario_id, version, args.model, args.base_url, api_key)
        path = args.out / f"{scenario_id}.v{version}.json"
        text = json.dumps(recording, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"{path}: HTTP {recording['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
