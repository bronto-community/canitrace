# OpenAI fixtures

Fixtures that check the OpenAI Chat Completions mock against the real API (ADR-0011).

## `chat-completions.schema.json` (fidelity B)

The JSON Schemas of `CreateChatCompletionResponse` and `ErrorResponse`, with every schema they
reference, extracted from OpenAI's published OpenAPI document.

- Source: <https://github.com/openai/openai-openapi/blob/d7c0e715ec6c6a06f9eb8d20cc3d5a0949a7096a/openapi.json>
- Commit: `d7c0e715ec6c6a06f9eb8d20cc3d5a0949a7096a` (2026-12-05)
- OpenAPI version: 3.1.0, `info.version` 2.3.0
- SHA-256 of `openapi.json` at that commit:
  `27fc4f67bfce93d5cb74c8239a19ada823b7c6dbb1d78719bc8226ecf12a8cba`

The extract is generated, never edited by hand. `tools/extract_openai_schemas.py` documents the
conversion: references are rewritten from `#/components/schemas/X` to `#/$defs/X`, and
non-validating annotations (`description`, `example`, `x-*`, the OpenAPI-only `discriminator`) are
dropped. OpenAPI 3.1 schemas are JSON Schema 2020-12, so no validation rule changes.

To regenerate, or to move to a newer commit (update this file to match):

```sh
COMMIT=d7c0e715ec6c6a06f9eb8d20cc3d5a0949a7096a
curl -sSfL -o /tmp/openapi.json \
  "https://raw.githubusercontent.com/openai/openai-openapi/$COMMIT/openapi.json"
shasum -a 256 /tmp/openapi.json
uv run python tools/extract_openai_schemas.py /tmp/openapi.json \
  tests/fixtures/openai/chat-completions.schema.json
```

## `recorded/` (recorded-response fidelity)

Real responses, one per scenario, recorded by a maintainer with `tools/record_openai.py` and a
real API key. Ids, fingerprints, timestamps and generated text are redacted before they are
written. This folder is absent until the first recording; the tests that compare the mock with
the recordings follow it (ADR-0011).
