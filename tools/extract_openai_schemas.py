"""Extract the OpenAI response schemas the mock is validated against (ADR-0011, fidelity B).

Reads OpenAI's published OpenAPI document (openapi.json from github.com/openai/openai-openapi),
takes the named component schemas and everything they reference, and writes one JSON Schema
(draft 2020-12) bundle with every schema under ``$defs``.

The spec is OpenAPI 3.1, whose schema objects are JSON Schema 2020-12, so the conversion is
mechanical and changes no validation rule:

- ``$ref`` values ``#/components/schemas/X`` become ``#/$defs/X``;
- annotations that do not validate are dropped to keep the extract small: ``description``,
  ``example``, ``examples`` and ``x-*`` extensions, and the OpenAPI-only ``discriminator``
  (a hint for code generators that JSON Schema validators ignore anyway).

    uv run python tools/extract_openai_schemas.py openapi.json \
        tests/fixtures/openai/chat-completions.schema.json
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

ROOTS = ("CreateChatCompletionResponse", "ErrorResponse")
COMPONENT_PREFIX = "#/components/schemas/"
DROPPED = frozenset({"description", "example", "examples", "discriminator"})
# Keywords whose value maps names to schemas, holds one schema, or lists schemas.
_SCHEMA_MAPS = frozenset({"properties", "patternProperties", "$defs", "dependentSchemas"})
_SCHEMA_ONE = frozenset(
    {
        "items",
        "not",
        "additionalProperties",
        "propertyNames",
        "contains",
        "if",
        "then",
        "else",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})

Schema = dict[str, Any]


def convert(schema: object) -> object:
    """One schema converted as described in the module docstring. Literal values are kept."""
    if not isinstance(schema, dict):
        return schema  # boolean schemas
    out: Schema = {}
    for key, value in cast(Schema, schema).items():
        if key in DROPPED or key.startswith("x-"):
            continue
        if key == "$ref":
            if not isinstance(value, str) or not value.startswith(COMPONENT_PREFIX):
                raise ValueError(f"unsupported $ref {value!r}")
            out[key] = "#/$defs/" + value.removeprefix(COMPONENT_PREFIX)
        elif key in _SCHEMA_MAPS:
            out[key] = {name: convert(sub) for name, sub in cast(Schema, value).items()}
        elif key in _SCHEMA_ONE:
            out[key] = convert(value)
        elif key in _SCHEMA_LISTS:
            out[key] = [convert(sub) for sub in cast(list[object], value)]
        else:
            out[key] = value
    return out


def _refs(schema: object) -> set[str]:
    if isinstance(schema, dict):
        found: set[str] = set()
        for key, value in cast(Schema, schema).items():
            if key == "$ref" and isinstance(value, str):
                found.add(value.removeprefix("#/$defs/"))
            else:
                found |= _refs(value)
        return found
    if isinstance(schema, list):
        found_in_list: set[str] = set()
        for item in cast(list[object], schema):
            found_in_list |= _refs(item)
        return found_in_list
    return set()


def extract(spec: Schema, roots: Sequence[str] = ROOTS) -> Schema:
    """The roots and every schema they reference, converted, under ``$defs``."""
    components = cast(Schema, spec["components"]["schemas"])
    defs: Schema = {}
    todo = list(roots)
    while todo:
        name = todo.pop()
        if name in defs:
            continue
        defs[name] = convert(components[name])
        todo.extend(sorted(_refs(defs[name]) - defs.keys()))
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": dict(sorted(defs.items())),
    }


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = Path(argv[0]), Path(argv[1])
    raw = source.read_bytes()
    bundle = extract(json.loads(raw))
    bundle["$comment"] = (
        f"Extracted by tools/extract_openai_schemas.py from openapi.json "
        f"sha256 {hashlib.sha256(raw).hexdigest()}. See README.md."
    )
    text = json.dumps(bundle, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
