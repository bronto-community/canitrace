# ADR-0018: The Anthropic Messages mock and per-API scenario truth

- Status: accepted
- Date: 2026-12-08
- Amends: ADR-0010 (scenarios carry the truth), ADR-0011 (one protocol), ADR-0013 (wiring)

## Context

Every subject so far calls OpenAI Chat Completions, so a scenario had one document with one set
of true values. The official Anthropic Python SDK (`anthropic-python`) speaks the Anthropic
Messages API. The interaction is the same (one non-streamed chat call; one served mostly from the
prompt cache; one rejected with HTTP 429), but some true values are the provider's own:

- `gen_ai.provider.name` is `anthropic`, and the response id has Anthropic's form (`msg_...`).
- Anthropic's stop reason for a normal end is `end_turn`. semconv 1.41.0 (the rubric's target)
  describes `gen_ai.response.finish_reasons` only as "reasons the model stopped generating
  tokens" and does not say whether a provider's value is reported as is or normalised; its
  output-message schema enumerates `stop`, `length`, `content_filter`, `tool_call` and `error`
  and also allows any other string. The OpenTelemetry project's
  Anthropic instrumentation reports `stop` (`end_turn` mapped), the SDK's own tracing reports
  `end_turn` (as `anthropic.message.stop_reason`).
- Anthropic reports `usage.input_tokens` without the tokens read from or written to the cache
  ("Total input tokens in a request is the summation of `input_tokens`,
  `cache_creation_input_tokens`, and `cache_read_input_tokens`", API reference, 2026-12-08).
  semconv 1.41.0's Anthropic page says `gen_ai.usage.input_tokens = input_tokens +
  cache_read_input_tokens + cache_creation_input_tokens` and that both cache counts MUST be
  added. The rubric's `usage.input_tokens` already expects the count with cached tokens included.

Streaming is not scripted for OpenAI either, so it is not added here.

## Decision

### One scenario, one document per API

- A scenario keeps its id and version across APIs. Each API it is spoken in has its own
  document with its own true values: `<id>.v<version>.json` is OpenAI Chat Completions (the
  default API, files unchanged, so every published result's `mock.script_sha256` still names a
  packaged document), `<id>.v<version>.<api>.json` any other API. The scenario schema's `api`
  gains `anthropic.messages`.
- The Anthropic documents have the OpenAI documents' values except `provider`, `response_id`
  and `finish_reasons`. Token counts are the conventions' counts: chat.cached's
  `input_tokens` is 1310 with 1280 read from cache, as for OpenAI; the mock serves
  `usage.input_tokens` 30.
- **Equivalents.** A truth may list other values that are as true as the provider's,
  `truth.equivalents.<key>`. The Anthropic documents accept `["stop"]` for
  `finish_reasons = ["end_turn"]`. Scoring accepts any of them on both axes (conformance still
  checks name and type strictly). Only `finish_reasons` may have equivalents; widening that is a
  schema change. The OpenAI documents have none, so no OpenAI outcome changes.
- The rubric is unchanged (version 1): every check reads its expectation from the truth, and
  loading the rubric now checks the truth keys of every API's document.

### Which API a run speaks

- A subject declares `api` in `subject.toml` (absent: `openai.chat_completions`).
  `anthropic-python` declares `anthropic.messages`. Loading a subject refuses a scenario with no
  document for its API.
- The run manifest's and the result's `scenario` record `api` when it is not the default, and
  only then, so OpenAI manifests and results keep their exact shape. The scorer, `measure`, the
  runner and the site read the truth of that API.
- The runner wires the subject to the mock with its SDK's own variables:
  `ANTHROPIC_BASE_URL=http://mock:8080` (the SDK appends `/v1/messages`) and a dummy
  `ANTHROPIC_API_KEY` for Anthropic, the OpenAI variables otherwise. Both pairs are reserved.
  The mock gets `--api` when it is not the default.

### The mock

- `canitrace.mock.anthropic_messages` is a pure core like the OpenAI one and shares its request
  and reply types, body limit and journal format. The server serves the one route of the
  scenario's API: `POST /v1/messages`.
- A success is a Message: `id`, `type`, `role`, `model`, one text block, `stop_reason`,
  `stop_sequence`, `stop_details`, `container` and `diagnostics` (null), and `usage` with input,
  output, cache read and cache creation tokens, `cache_creation` by duration, `server_tool_use`
  (null), `service_tier`, `inference_geo`, `speed` and `output_tokens_details`, the fields of the
  API reference's example. The error scenario is a 429 `rate_limit_error` in Anthropic's
  envelope (`type: "error"`, `error.type`, `error.message`, `request_id`). Every reply has a
  `request-id` header, `req_canitrace_<seq>`.
- Violations are those of the OpenAI mock plus `missing_max_tokens` (the API requires it), in
  Anthropic's error envelope: 404 `not_found_error`, 413 `request_too_large`, 400
  `invalid_request_error`.
- The journal keeps, besides the user agent and `x-stainless-*`, the values of
  `anthropic-version` and `anthropic-beta`. `x-api-key`, `authorization` and the trace context
  the SDK propagates (`traceparent`, a per-run value) are recorded by name only.

### Fidelity

- **A, the official SDK**: `anthropic` 2.18.0 (dev dependency) parses every reply into the true
  values, cached tokens included, and raises `RateLimitError` with type `rate_limit_error`.
- **B, the published shape**: Anthropic publishes no machine-readable schema we found. Every
  reply must have exactly the keys and JSON types of the response examples in the API reference
  (copied 2026-12-08 to `tests/fixtures/anthropic/documented/`), with documented nulls allowed.
- **C, recorded responses**: `tools/record_anthropic.py` records and redacts them, as for
  OpenAI. None is recorded yet (it needs a maintainer's key); until then the tests for them skip.

## Consequences

- A provider protocol is added as data (one document per scenario), one mock module and one
  wiring entry; no rubric version and no change to existing results.
- Scores for different providers stay comparable per scenario, because the interaction and the
  token counts are the same and only provider facts differ.
- Equivalents are a judgement encoded in the scenario documents; each one must be justified by
  the conventions, as here.
- Fidelity C for Anthropic is outstanding until a maintainer records responses.

## Amendment, 2026-12-08: what the recorded responses showed

Responses recorded from `claude-haiku-5-5` (fidelity C, `tests/fixtures/anthropic/recorded/`)
differ from the API reference's example in one way: a text block has no `citations` key and
`usage` no `server_tool_use` key when they are null; the reference documents both as "or null"
and its example carries them. The mock follows the real API and leaves both out; `anthropic`
2.18.0 reads an absent one as None. Fidelity B accepts their absence and nothing else; C stays
exact.

The chat.cached recording turns thinking off (`thinking: {"type": "disabled"}`). Its long cached
system prompt is the recorder's, not the subject's, and a model that thinks by default spent all
of the subject's `max_tokens` thinking about it. The subject's own request (chat.basic's) got a
plain text reply, which is the structure the mock serves.
