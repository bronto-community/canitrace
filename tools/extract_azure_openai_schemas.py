"""Extract the Azure OpenAI response schemas the mock is validated against (ADR-0025, fidelity B).

Reads Microsoft's published OpenAPI document for the Azure OpenAI v1 API
(``specification/ai/data-plane/OpenAI.v1/azure-v1-v1-generated.json`` in
github.com/Azure/azure-rest-api-specs) and writes one JSON Schema (draft 2020-12) bundle with
two roots and everything they reference under ``$defs``:

- ``AzureCreateChatCompletionResponse``: the non-streamed member of the ``anyOf`` that
  ``POST /chat/completions`` answers with on 200 (the other member is the streamed chunk);
- ``AzureErrorObject``: the object of its ``default`` (error) response.

The document is OpenAPI 3.2, whose schema objects are JSON Schema 2020-12. The conversion is
``tools/extract_openai_schemas.py``'s and changes no validation rule: references are rewritten
to ``#/$defs/X`` and non-validating annotations are dropped.

    uv run python -m tools.extract_azure_openai_schemas azure-v1-v1-generated.json \
        tests/fixtures/azure-openai/chat-completions.schema.json
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from tools.extract_openai_schemas import extract

Schema = dict[str, Any]

PATH = "/chat/completions"
RESPONSE = "AzureCreateChatCompletionResponse"
ERROR = "AzureErrorObject"


def roots(spec: Schema) -> Schema:
    """The two root schemas, taken from the operation's responses."""
    responses = cast(Schema, spec["paths"][PATH]["post"]["responses"])
    members = cast(list[Schema], responses["200"]["content"]["application/json"]["schema"]["anyOf"])
    (response,) = [m for m in members if m["properties"]["object"]["enum"] == ["chat.completion"]]
    error = cast(Schema, responses["default"]["content"]["application/json"]["schema"])
    return {RESPONSE: response, ERROR: error}


def extract_azure(spec: Schema) -> Schema:
    components = {**cast(Schema, spec["components"]["schemas"]), **roots(spec)}
    return extract({"components": {"schemas": components}}, (RESPONSE, ERROR))


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = Path(argv[0]), Path(argv[1])
    raw = source.read_bytes()
    bundle = extract_azure(json.loads(raw))
    bundle["$comment"] = (
        f"Extracted by tools/extract_azure_openai_schemas.py from azure-v1-v1-generated.json "
        f"sha256 {hashlib.sha256(raw).hexdigest()}. See README.md."
    )
    text = json.dumps(bundle, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
