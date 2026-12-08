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
written.

To record, put the key in a private file outside the checkout (works from every worktree):

```
mkdir -p ~/.config/canitrace && touch ~/.config/canitrace/secrets.env && chmod 600 ~/.config/canitrace/secrets.env
echo 'OPENAI_API_KEY=...' >> ~/.config/canitrace/secrets.env
uv run python -m tools.record_openai --model <a current chat model>
```

`$OPENAI_API_KEY` wins if set; `$CANITRACE_SECRETS_FILE` overrides the file location.

- Recorded 2026-12-07 with `gpt-4.1-mini` (answered as `gpt-4.1-mini-2025-04-14`).
- `chat.cached`: 2816 of 3018 prompt tokens were served from cache, and `prompt_tokens` includes
  them.
- `chat.error` is a **404 `model_not_found`**, not a 429: a real rate limit cannot be triggered on
  purpose. It is compared with the mock's 429 for the error envelope only.

`tests/test_mock_fidelity.py` checks that every mock reply has the same structure (keys and value
types) as its recording and that every recording validates against the published schema.
Re-record when a scenario with a new response shape is added, or to check for drift.
