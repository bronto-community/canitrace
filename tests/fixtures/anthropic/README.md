# Anthropic fixtures

Fixtures that check the Anthropic Messages mock against the real API (ADR-0018).

## `documented/` (fidelity B)

Anthropic publishes no machine-readable schema of the Messages API that we found (the SDK
repository's `.stats.yml` names no OpenAPI document). Instead, these are the response examples of
Anthropic's API reference, copied verbatim on 2026-12-08:

- `message.json`: the "Response (200)" example of `POST /v1/messages`,
  <https://platform.claude.com/docs/en/api/messages/create>.
- `error.json`: the error shape example, <https://platform.claude.com/docs/en/api/errors>.
- `tool-use.json`: the "Example API response with a `tool_use` content block" of
  <https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls>, copied
  verbatim on 2026-12-15. It is an excerpt (no usage), so only its `tool_use` block is compared:
  a tool turn's blocks must have exactly its keys and types (ADR-0033). The page lists the same
  three fields besides `type` (`id`, `name`, `input`); `toolset_name` is only for computer and
  browser use.

The same pages document which fields may be null (`container`, `diagnostics`, `stop_details`,
`stop_sequence`, `usage.server_tool_use`, among others). `tests/test_mock_fidelity_anthropic.py`
checks that every mock reply has exactly the keys of its example, each with the example's JSON
type or a documented null. Two documented-nullable keys may be absent, `content[].citations` and
`usage.server_tool_use`: the real API leaves them out when they are null (see below), and so
does the mock. Update the examples when the reference changes, with the date here.

## Recorded responses (fidelity C)

`recorded/` holds real responses, recorded 2026-12-08 from `claude-haiku-5-5` with
`tools/record_anthropic.py` and redacted (ids, generated text, error messages). Every mock reply
must have exactly their keys and JSON types.

- `chat.basic`: a 200 with one text block, `end_turn`.
- `chat.cached`: a 200 whose usage reads 10402 tokens from the cache. Deviation from the
  subject's request: the subject sends no system prompt (its request is chat.basic's), the
  recorder adds a long cached one to make the cache work, and sends `thinking: {"type":
  "disabled"}`. Without it, Claude Haiku 5.5, which thinks adaptively by default, thought about
  the long prompt and spent all 64 `max_tokens` on thinking (`stop_reason: max_tokens`, only a
  `thinking` block). The subject's own request got a plain text reply (chat.basic), which is what
  the mock serves. Haiku 5.5 accepts `disabled` at its default effort
  (<https://platform.claude.com/docs/en/build-with-claude/thinking>, 2026-12-08); record with a
  model that does.
- `chat.error`: a 404 `not_found_error` for a model that does not exist, since a real 429
  cannot be provoked; it has the error envelope of the mock's 429.

What the recordings showed: the text block has no `citations` key and usage no `server_tool_use`
key when they are null, though the API reference's example has both. The mock leaves them out
(ADR-0018, amended 2026-12-08). Usage also carries `cache_creation`, `inference_geo`,
`output_tokens_details`, `service_tier` and `speed`, as the mock already did.

To record, put the key in a private file outside the checkout (works from every worktree):

```
mkdir -p ~/.config/canitrace && touch ~/.config/canitrace/secrets.env && chmod 600 ~/.config/canitrace/secrets.env
echo 'ANTHROPIC_API_KEY=...' >> ~/.config/canitrace/secrets.env
uv run python -m tools.record_anthropic --model <a current model>
```

`$ANTHROPIC_API_KEY` wins if set; `$CANITRACE_SECRETS_FILE` overrides the file location.
