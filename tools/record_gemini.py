"""Record real Gemini API generateContent responses for the mock's fidelity tests (ADR-0004,
ADR-0023).

A maintainer runs this by hand with a real API key; CI never does. For each scenario it sends a
request of the scenario's shape to the Gemini Developer API and writes the raw response body,
redacted, with its status and the names of its response headers, to
``tests/fixtures/gemini/recorded/<scenario>.v<version>.json``.

    uv run python -m tools.record_gemini --model gemini-3.5-flash-lite

The key comes from $GEMINI_API_KEY or, if unset, from ~/.config/canitrace/secrets.env (or
$CANITRACE_SECRETS_FILE); see tools/secrets_file.py. That file must be chmod 600. The key is sent
in the ``x-goog-api-key`` header, as the Google GenAI SDK sends it, never in the URL.

Redaction replaces the response id, generated text, thought signatures and error messages (which
can name a project). Response header values are not recorded, only their names; the value of
``x-gemini-service-tier`` is recorded as well, since the mock serves one. Review the files before
committing them.

Shapes per scenario, against ``/v1/models/{model}:generateContent`` (the API version the SDK
uses by default):

- ``chat.basic``: the subject's own request, one short user message with ``maxOutputTokens`` 64.
- ``chat.cached``: implicit caching, on by default for Gemini 2.5 and newer: a long, fixed
  prefix (above the model's minimum for implicit caching) followed by the same short message,
  sent until a response reports ``cachedContentTokenCount`` (at most four times); the last
  response is recorded. The subject sends no prefix (its chat.cached request is chat.basic's);
  the long one is the recorder's, to make the cache work. A cache hit is likely, not
  guaranteed; the tool says so when none came.
- ``chat.error``: a real 429 cannot be provoked on demand without exhausting a quota, so this
  records the error response to a request for a model that does not exist. It has the same
  error envelope (``{"error": {"code", "message", "status"}}``).
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from tools import secrets_file

Doc = dict[str, Any]

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"
API_VERSION = "v1"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "gemini" / "recorded"
SCENARIOS = (("chat.basic", 1), ("chat.cached", 1), ("chat.error", 1))
REDACTED = "REDACTED"
MISSING_MODEL = "canitrace-model-that-does-not-exist"
MAX_TOKENS = 64
CACHE_ATTEMPTS = 4
KEPT_HEADER = "x-gemini-service-tier"
_FILLER = "The quick brown fox jumps over the lazy dog while the mock keeps count. "


def redact(body: Doc) -> Doc:
    """A copy of a response body with the id, generated text and error messages replaced."""
    out = copy.deepcopy(body)
    if isinstance(out.get("responseId"), str):
        out["responseId"] = REDACTED
    for candidate in cast(list[Doc], out.get("candidates") or []):
        content = cast(Doc, candidate.get("content") or {})
        for part in cast(list[Doc], content.get("parts") or []):
            for key in ("text", "thoughtSignature"):
                if isinstance(part.get(key), str):
                    part[key] = REDACTED
    error = out.get("error")
    if isinstance(error, dict) and isinstance(cast(Doc, error).get("message"), str):
        cast(Doc, error)["message"] = REDACTED
    return out


def request_body(scenario_id: str) -> Doc:
    """The generateContent body a scenario's subject would send (the model is in the path)."""
    message = {"role": "user", "parts": [{"text": "Say hello."}]}
    body: Doc = {"contents": [message], "generationConfig": {"maxOutputTokens": MAX_TOKENS}}
    if scenario_id == "chat.cached":
        prefix = {"role": "user", "parts": [{"text": _FILLER * 600}]}
        return {**body, "contents": [prefix, message]}
    if scenario_id in ("chat.basic", "chat.error"):
        return body
    raise ValueError(f"no request shape for {scenario_id}")


def _post(base_url: str, api_key: str, model: str, body: Doc) -> tuple[int, list[str], str, Doc]:
    url = f"{base_url.rstrip('/')}/{API_VERSION}/models/{model}:generateContent"
    request = urllib.request.Request(  # noqa: S310 (the URL is the maintainer's own argument)
        url,
        data=json.dumps(body).encode(),
        headers={"x-goog-api-key": api_key, "content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            status, headers, data = response.status, response.headers, response.read()
    except urllib.error.HTTPError as e:
        status, headers, data = e.code, e.headers, e.read()
    names = sorted({str(name).lower() for name in headers})
    tier = str(headers.get(KEPT_HEADER) or "")
    return status, names, tier, cast(Doc, json.loads(data))


def _cached(response: Doc) -> bool:
    return bool(cast(Doc, response.get("usageMetadata") or {}).get("cachedContentTokenCount"))


def record(scenario_id: str, version: int, model: str, base_url: str, api_key: str) -> Doc:
    body = request_body(scenario_id)
    target = MISSING_MODEL if scenario_id == "chat.error" else model
    status, names, tier, response = _post(base_url, api_key, target, body)
    if scenario_id == "chat.cached":
        for _ in range(CACHE_ATTEMPTS - 1):
            if _cached(response):
                break
            status, names, tier, response = _post(base_url, api_key, target, body)
        if not _cached(response):
            print(f"record_gemini: {scenario_id}: no implicit cache hit; rerun", file=sys.stderr)
    reasons = [c.get("finishReason") for c in cast(list[Doc], response.get("candidates") or [])]
    if status == 200 and reasons != ["STOP"]:
        print(f"record_gemini: {scenario_id}: finish reasons {reasons}; review it", file=sys.stderr)
    return {
        "scenario": scenario_id,
        "version": version,
        "request": {
            "model": target,
            "api_version": API_VERSION,
            "message_count": len(body["contents"]),
            **({"cached_prefix": True} if scenario_id == "chat.cached" else {}),
        },
        "status": status,
        "header_names": names,
        "service_tier_header": tier or None,
        "body": redact(response),
    }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    parser.add_argument("--model", required=True, help="a current model id to record")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    try:
        api_key = secrets_file.api_key("GEMINI_API_KEY")
    except secrets_file.SecretsFileError as exc:
        print(f"record_gemini: {exc}", file=sys.stderr)
        return 2
    if not api_key:
        print(
            f"record_gemini: set GEMINI_API_KEY or add it to {secrets_file.secrets_path()}",
            file=sys.stderr,
        )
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
