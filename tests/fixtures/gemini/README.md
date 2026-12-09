# Gemini fixtures

Fixtures that check the Gemini API generateContent mock against the real API (ADR-0023).

## `generate-content.discovery.json` (fidelity B)

Google describes its REST APIs in machine-readable discovery documents. This file holds the
schemas of `GenerateContentResponse` and `Status` and every schema they reference, extracted from
the Gemini API's discovery document for API version `v1`, the version the Google GenAI SDK
speaks by default.

- Source: <https://generativelanguage.googleapis.com/$discovery/rest?version=v1>
- Fetched: 2026-12-08, `revision` 20261208
- SHA-256 of the document as fetched:
  `0308ed543d2dd16526ed345bbcd283d393ca3fe91786d4523db643ca6d66e33e`

The extract is generated, never edited by hand. `tools/extract_gemini_schemas.py` documents it:
only annotations that constrain nothing are dropped (`description`, `enumDescriptions`,
`enumDeprecated`, `deprecated`). Discovery schemas are not JSON Schema;
`tests/test_mock_fidelity_gemini.py` reads them directly: every success may have only described
fields, with their JSON types (32-bit integers as numbers, 64-bit ones as strings, Google's JSON
mapping) and enum values. Discovery documents do not mark fields as required, so the check
cannot ask for any.

Errors are not in the discovery document beyond `Status` (`code`, `message`, `details`). The
envelope, `{"error": {"code", "message", "status", "details"}}`, with `code` the HTTP status
and `status` its canonical `google.rpc.Code` name, is Google's JSON error model
(<https://google.aip.dev/193>), which the test also checks.

To regenerate, or to move to a newer revision (update this file to match):

```sh
curl -sSf -o /tmp/discovery.json \
  'https://generativelanguage.googleapis.com/$discovery/rest?version=v1'
shasum -a 256 /tmp/discovery.json
uv run python tools/extract_gemini_schemas.py /tmp/discovery.json \
  tests/fixtures/gemini/generate-content.discovery.json
```

Facts the discovery document does not give, and where they come from:

- `promptTokenCount` includes the cached tokens: the API reference describes it as "Number of
  tokens in the prompt. When `cached_content` is set, this is still the total effective prompt
  size", and `cachedContentTokenCount` as the "number of tokens in the cached part of the
  prompt" (<https://ai.google.dev/api/generate-content#UsageMetadata>, 2026-12-08).
- A success carries an `x-gemini-service-tier` response header, `standard` for a request that
  asks for no tier, and `usageMetadata.serviceTier`. The priority inference guide tells
  developers to read the header; a real response captured by a public project (a Gemini 3.1
  Flash-Lite response, 2026-06-10) shows it with `standard` on an ordinary request, next to
  `serviceTier: "standard"`, `index` 0 on the candidate and `promptTokensDetails`. Whether error
  responses carry the header is not documented; the recorded 404 has none, and the mock does
  not send it on errors.
- The 429 message, "Resource has been exhausted (e.g. check quota).", is the generic message of
  `RESOURCE_EXHAUSTED` in Google APIs; real quota errors may say more and carry `details`
  (`QuotaFailure`, `RetryInfo`), which the mock leaves out.

## Recorded responses (fidelity C)

`recorded/` holds responses recorded on 2026-12-09 from `gemini-3.5-flash-lite` on the `v1` API
(chat.basic 200, chat.cached 200, chat.error 404). To record again, put the key in a private
file outside the checkout (works from every worktree):

```
mkdir -p ~/.config/canitrace && touch ~/.config/canitrace/secrets.env && chmod 600 ~/.config/canitrace/secrets.env
echo 'GEMINI_API_KEY=...' >> ~/.config/canitrace/secrets.env
uv run python -m tools.record_gemini --model gemini-3.5-flash-lite
```

`$GEMINI_API_KEY` wins if set; `$CANITRACE_SECRETS_FILE` overrides the file location.
`tests/test_recordings_privacy.py` checks every recording for project numbers, keys and other
identifying values; review the files before committing them anyway.

What the 2026-12-09 recording showed (ADR-0023, amendment of that date):

- no `thoughtsTokenCount` for the subject's request (`totalTokenCount` is prompt plus
  candidates), but the text part carries a `thoughtSignature`; the mock now serves a fixed one;
- `modelVersion` is the requested model id;
- `x-gemini-service-tier: standard` on the successes and no such header on the error, as the
  mock does;
- `chat.cached` (an implicit cache hit): `promptTokenCount` includes `cachedContentTokenCount`,
  and `cacheTokensDetails` is a list of modality counts, as the mock serves.

`chat.error` records a 404 `NOT_FOUND` for a model that does not exist, since a real 429 cannot
be provoked on demand; it has the error envelope of the mock's 429.
