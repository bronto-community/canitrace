"""Extract the Gemini API response schemas the mock is validated against (ADR-0023, fidelity B).

Reads the Gemini API's discovery document (Google's machine-readable description of the REST
API, ``https://generativelanguage.googleapis.com/$discovery/rest?version=v1``), takes the
schemas of generateContent's response and of the error status, and everything they reference,
and writes them as one JSON document:

    {"$comment": ..., "revision": ..., "version": ..., "schemas": {name: schema, ...}}

Discovery schemas are not JSON Schema; the fidelity test reads them as they are (``type``,
``properties``, ``items``, ``$ref``, ``enum``, ``format``). Only annotations that do not
constrain a value are dropped to keep the extract small: ``description``, ``enumDescriptions``,
``enumDeprecated`` and ``deprecated``. Nothing else changes.

    uv run python tools/extract_gemini_schemas.py discovery.json \
        tests/fixtures/gemini/generate-content.discovery.json
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

ROOTS = ("GenerateContentResponse", "Status")
DROPPED = frozenset({"description", "enumDescriptions", "enumDeprecated", "deprecated"})

Schema = dict[str, Any]


def strip(schema: object) -> object:
    """A schema without its non-constraining annotations. Property names are kept as they are."""
    if isinstance(schema, list):
        return [strip(item) for item in cast(list[object], schema)]
    if not isinstance(schema, dict):
        return schema
    out: Schema = {}
    for key, value in cast(Schema, schema).items():
        if key in DROPPED:
            continue
        if key == "properties":
            out[key] = {name: strip(v) for name, v in cast(Schema, value).items()}
        else:
            out[key] = strip(value)
    return out


def references(schema: object) -> set[str]:
    """Every schema name a schema refers to with ``$ref``."""
    if isinstance(schema, list):
        return {name for item in cast(list[object], schema) for name in references(item)}
    if not isinstance(schema, dict):
        return set()
    found: set[str] = set()
    for key, value in cast(Schema, schema).items():
        if key == "$ref" and isinstance(value, str):
            found.add(value)
        else:
            found |= references(value)
    return found


def extract(discovery: Schema, roots: Sequence[str] = ROOTS) -> dict[str, Schema]:
    """The root schemas and every schema they reach, stripped, by name."""
    schemas = cast(dict[str, Schema], discovery["schemas"])
    out: dict[str, Schema] = {}
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in out:
            continue
        out[name] = cast(Schema, strip(schemas[name]))
        pending.extend(sorted(references(schemas[name]) - set(out)))
    return dict(sorted(out.items()))


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = Path(argv[0]), Path(argv[1])
    data = source.read_bytes()
    discovery = cast(Schema, json.loads(data))
    document = {
        "$comment": (
            "Extracted by tools/extract_gemini_schemas.py from the discovery document sha256 "
            f"{hashlib.sha256(data).hexdigest()}. See README.md."
        ),
        "revision": discovery["revision"],
        "version": discovery["version"],
        "schemas": extract(discovery),
    }
    target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", "utf-8")
    print(f"{target}: {len(document['schemas'])} schemas")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
