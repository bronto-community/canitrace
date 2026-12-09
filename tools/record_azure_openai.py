"""Record real Azure OpenAI chat completions responses for the mock's fidelity tests (ADR-0004,
ADR-0025).

A maintainer runs this by hand against their own Azure OpenAI resource; CI never does. For each
scenario it sends a request of the scenario's shape to the resource's v1 API and writes the
response body, redacted, with its status and the names of its response headers, to
``tests/fixtures/azure-openai/recorded/<scenario>.v<version>.json``.

    uv run python -m tools.record_azure_openai --deployment gpt-5-mini

The resource endpoint (``https://<resource>.openai.azure.com``) and its key come from
$AZURE_OPENAI_ENDPOINT and $AZURE_OPENAI_API_KEY or, if unset, from
~/.config/canitrace/secrets.env (or $CANITRACE_SECRETS_FILE); see tools/secrets_file.py. That file
must be chmod 600. The request goes to ``<endpoint>/openai/v1/chat/completions`` with the key as
``Authorization: Bearer``, exactly as the OpenAI SDK's ``OpenAI`` client sends it, so a success
also shows that the v1 API takes the key that way.

Redaction replaces the response id, system fingerprint, ``created`` timestamp, generated text
(content and refusal) and error messages (which can name the resource or deployment). Response
header values are not recorded, only their names; the endpoint is never written. Review the
files before committing them.

Shapes per scenario:

- ``chat.basic``: one short user message to the deployment.
- ``chat.cached``: a long, fixed prompt (above the 1024 tokens prompt caching needs) sent twice;
  the second response is recorded, so its usage shows cached tokens if the cache was hit.
- ``chat.error``: a real HTTP 429 cannot be provoked on demand, so this records the error
  response to a request for a deployment that does not exist. It has the error envelope.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from tools import secrets_file
from tools.record_openai import REDACTED, redact

Doc = dict[str, Any]

__all__ = ["REDACTED", "main", "record", "redact", "request_body"]

DEFAULT_OUT = (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "azure-openai" / "recorded"
)
SCENARIOS = (("chat.basic", 1), ("chat.cached", 1), ("chat.error", 1))
MISSING_DEPLOYMENT = "canitrace-deployment-that-does-not-exist"
_FILLER = "The quick brown fox jumps over the lazy dog while the mock keeps count. "


def request_body(scenario_id: str, deployment: str) -> Doc:
    """The request a scenario's subject would send, aimed at a real deployment."""
    if scenario_id == "chat.basic":
        messages = [{"role": "user", "content": "Say hello."}]
    elif scenario_id == "chat.cached":
        messages = [
            {"role": "system", "content": _FILLER * 200},
            {"role": "user", "content": "Say hello."},
        ]
    elif scenario_id == "chat.error":
        return {"model": MISSING_DEPLOYMENT, "messages": [{"role": "user", "content": "Hello."}]}
    else:
        raise ValueError(f"no request shape for {scenario_id}")
    return {"model": deployment, "messages": messages}


def _post(endpoint: str, api_key: str, body: Doc) -> tuple[int, list[str], Doc]:
    request = urllib.request.Request(  # noqa: S310 (the URL is the maintainer's own setting)
        f"{endpoint.rstrip('/')}/openai/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            status, headers, data = response.status, response.headers, response.read()
    except urllib.error.HTTPError as e:
        status, headers, data = e.code, e.headers, e.read()
    names = sorted({str(name).lower() for name in headers})
    return status, names, cast(Doc, json.loads(data))


def record(scenario_id: str, version: int, deployment: str, endpoint: str, api_key: str) -> Doc:
    body = request_body(scenario_id, deployment)
    if scenario_id == "chat.cached":
        _post(endpoint, api_key, body)  # warm the prompt cache
    status, names, response = _post(endpoint, api_key, body)
    return {
        "scenario": scenario_id,
        "version": version,
        "request": {"model": body["model"], "message_count": len(body["messages"])},
        "status": status,
        "header_names": names,
        "body": redact(response),
    }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    parser.add_argument("--deployment", required=True, help="a deployment of a current model")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        endpoint = secrets_file.api_key("AZURE_OPENAI_ENDPOINT")
        api_key = secrets_file.api_key("AZURE_OPENAI_API_KEY")
    except secrets_file.SecretsFileError as exc:
        print(f"record_azure_openai: {exc}", file=sys.stderr)
        return 2
    if not endpoint or not api_key:
        print(
            "record_azure_openai: set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY or add them "
            f"to {secrets_file.secrets_path()}",
            file=sys.stderr,
        )
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    for scenario_id, version in SCENARIOS:
        recording = record(scenario_id, version, args.deployment, endpoint, api_key)
        path = args.out / f"{scenario_id}.v{version}.json"
        text = json.dumps(recording, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"{path}: HTTP {recording['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
