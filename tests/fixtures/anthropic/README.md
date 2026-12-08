# Anthropic fixtures

Fixtures that check the Anthropic Messages mock against the real API (ADR-0018).

## `documented/` (fidelity B)

Anthropic publishes no machine-readable schema of the Messages API that we found (the SDK
repository's `.stats.yml` names no OpenAPI document). Instead, these are the response examples of
Anthropic's API reference, copied verbatim on 2026-12-08:

- `message.json`: the "Response (200)" example of `POST /v1/messages`,
  <https://platform.claude.com/docs/en/api/messages/create>.
- `error.json`: the error shape example, <https://platform.claude.com/docs/en/api/errors>.

The same pages document which fields may be null (`container`, `diagnostics`, `stop_details`,
`stop_sequence`, `usage.server_tool_use`, among others). `tests/test_mock_fidelity_anthropic.py`
checks that every mock reply has exactly the keys of its example, each with the example's JSON
type or a documented null. Update the examples when the reference changes, with the date here.

## Recorded responses (fidelity C)

Not recorded yet: that needs a maintainer with a real API key (ADR-0018). Until then fidelity
rests on the official SDK (A) and the documented examples (B).
