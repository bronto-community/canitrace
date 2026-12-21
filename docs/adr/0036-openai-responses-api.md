# ADR-0036: The OpenAI Responses API in the mock

- Status: proposed
- Date: 2026-12-21
- Amends: ADR-0011 (the mock speaks a second OpenAI protocol), ADR-0018 (per-API truth),
  ADR-0033 (tool turns in a sixth API)

## Context

The mock speaks OpenAI's Chat Completions API (`openai.chat_completions`). OpenAI's newer
Responses API (`POST /v1/responses`) is what the OpenAI Agents SDK calls by default, in Python
(`openai-agents`) and in Node (`@openai/agents`). The SDK can be switched to Chat Completions,
and the first agent subjects do so because the mock had nothing else. That measures a mode most
applications do not run.

What we know, checked on 2026-12-21:

- **The protocol.** A Response has `object: "response"`, a `status` (`completed`, `incomplete`,
  `failed`, ...), a list of `output` items and `usage` with `input_tokens` (cached tokens
  included), `input_tokens_details.cached_tokens`, `output_tokens` and `total_tokens`. Text is
  an output item `{"type": "message", "role": "assistant", "content": [{"type":
  "output_text"}]}`. A tool call is an output item `{"type": "function_call", "call_id", "name",
  "arguments"}`, with the arguments as a JSON string. Its result comes back as an input item
  `{"type": "function_call_output", "call_id", "output"}`. Function tools are declared flat:
  `{"type": "function", "name", "parameters"}`. There is no finish reason. Errors use the same
  `{"error": {"message", "type", "param", "code"}}` envelope as Chat Completions.
- **Streaming.** With `stream: true` the reply is server-sent events, each with a
  `sequence_number`. For text the events are `response.created`, `response.in_progress`,
  `response.output_item.added`, `response.content_part.added`, `response.output_text.delta`
  (one or more), `response.output_text.done`, `response.content_part.done`,
  `response.output_item.done` and `response.completed`. For a function call, the content events
  are replaced by `response.function_call_arguments.delta` and `.done`. No `[DONE]` follows.
- **The SDKs check the stream.** openai-python's accumulator
  (`lib/streaming/responses/_responses.py`) refuses a stream that does not start with
  `response.created`, sends content for an item before `output_item.added`, changes an item's
  or the response's id, completes with unfinished items, or ends without `response.completed`.
  openai-node's `ResponseStream.ts` has the same identity checks, but it accepts a stream that
  ends without `response.completed`.
- **Continuation.** A request can name a stored response in `previous_response_id` and send
  only the new input items, such as the function results.
- **The Agents SDK.** `Runner.run` sends `stream` unset; `Runner.run_streamed` sends `stream:
  true`. It sends `input`, `include`, `model` and `tools` every time, and
  `previous_response_id`, `instructions` and `store` only when they are set
  (`openai-agents` 0.28.0, `models/openai_responses.py`).
- **The instrumentation.** `opentelemetry-instrumentation-genai-openai` 1.4b0 traces
  `responses.create` as operation `chat`. It derives finish reasons from the status and the
  output items: `completed` gives `stop` for a message and `tool_call` for a function call
  (`response_extractors.py`). It reads cached tokens from
  `usage.input_tokens_details.cached_tokens`. `-openai-agents` 1.4b0 sets no finish reasons.
- **The conventions.** They define no operation name for the Responses API, so `chat` applies,
  and they give no finish-reason mapping for it (semantic-conventions-genai,
  `docs/openai/README.md`).

## Decision

### A sixth API, `openai.responses`

The mock gets a second OpenAI protocol, `openai.responses`, in its own pure core,
`canitrace.mock.openai_responses`. It reuses the Chat Completions core's request and reply
types, body limit, response headers and journal format. Its route is `POST /v1/responses` under
the same base URL. A subject uses it by setting `api = "openai.responses"` in `subject.toml`.
The default OpenAI wiring (`OPENAI_BASE_URL`) applies unchanged. `openai.responses` is added to
the `api` enums of the scenario, subject, run manifest and result schemas.

### Scenario parity

Every scenario has an `openai.responses` document: `chat.basic`, `chat.cached`, `chat.error`,
`tool.call` and `agent.loop`. Each has the same calls, models, token counts, cached tokens,
tools, tool calls, call ids and agent name as the Chat Completions document. Response ids take
the API's form, `resp_canitrace_<scenario>_<n>`. Message items are `msg_<suffix>` and
function-call items are `fc_<suffix>`, derived from the response id and the call id. A tool
turn answers with its function calls and no text, as in ADR-0033. `chat.error` answers HTTP 429
with the `rate_limit_exceeded` envelope, streamed or not.

### Finish reasons

The truth's `finish_reasons` is what the API reports, the status: `["completed"]`. Its
equivalents are the conventions' values that instrumentations derive from it: `[["stop"]]` for
a text turn and `[["tool_call"]]` for a tool turn. This follows the pattern of Bedrock's
`end_turn` and Anthropic's `tool_use` (ADR-0018, ADR-0033). The mock sends the truth's first
finish reason as `status`.

### Streaming is accepted and journaled

Unlike the Chat Completions mock, which rejects `stream: true` as `stream_unsupported`, this
mock serves a stream. A request with `stream: true` gets the same Response as the events listed
above, with `content-type: text/event-stream`, sent whole with a content length. The SDKs read
it event by event all the same. Text arrives as one delta per word, and a function call's
arguments as one delta. The journal records `stream` as it does for every API, so a result can
tell a streamed run from one that was not. A `stream` value that is not a boolean is the
violation `invalid_stream`. A missing or empty `input` is the violation `missing_input`.

### `previous_response_id`

A request continues the previous turn when its `previous_response_id` names that turn's
response id. The mock keeps no state, so the request then needs only the previous turn's tool
results and may leave out the tools, as with Anthropic's threads (`script.continues_previous_turn`,
ADR-0033). Any other `previous_response_id` counts for nothing: the request must carry every
earlier result. For scenarios with tools, the journal records `previous_response` (true or
false), never the id.

## Alternatives not taken

- **Keep the agent subjects on Chat Completions.** This is cheaper, but it measures a
  non-default mode of the SDK, and the Responses spans of the instrumentation would go
  unmeasured.
- **Reject streaming, as the other mocks do.** `Runner.run_streamed` is a common way to run an
  agent. A rejection would turn a client choice into a failed run without saying anything about
  telemetry.
- **Truth `finish_reasons: ["stop"]` / `["tool_call"]`.** This would put the instrumentation's
  derivation into the truth. The API reports a status, and equivalents exist for exactly this
  case.

## Consequences

- The OpenAI Agents SDK subjects can drop `OpenAIChatCompletionsModel` (Python) or the Chat
  Completions model class (Node), set `api = "openai.responses"` and run their default mode.
  Their results are then new measurements, not a re-run.
- The tests drive the mock with the pinned `openai` SDK (3.65.0) in every scenario, through
  `create`, `create(stream=True)`, the `responses.stream` helper and the async client
  (`tests/test_mock_openai_responses.py`). The cross-API tool rules cover the new core too
  (`tests/test_mock_tools.py`).
- There is no fidelity B yet (a check of the reply bodies against OpenAI's published schema),
  and no fidelity C (a recording from the real API). Both are outstanding, as is a test with
  openai-node.
- A streamed reply is sent whole, so time-to-first-token and other streaming timing are not
  meaningful against the mock.

## Sources (fetched 2026-12-21)

- OpenAI API reference, Responses:
  https://developers.openai.com/api/reference/resources/responses; streaming events:
  https://developers.openai.com/api/reference/resources/responses/streaming-events; error codes:
  https://developers.openai.com/api/docs/guides/error-codes
- openai-python 3.65.0 (pinned) and 3.74.1 (latest, 2026-12-18), `src/openai/types/responses/`
  and `src/openai/lib/streaming/responses/_responses.py`:
  https://github.com/openai/openai-python/tree/v3.74.1/src/openai
- openai-node 7.80.0 (latest, 2026-12-19), `src/lib/responses/ResponseStream.ts` and
  `src/core/streaming.ts`: https://github.com/openai/openai-node/tree/master/src
- openai-agents-python 0.28.0, `src/agents/models/openai_responses.py`:
  https://github.com/openai/openai-agents-python/blob/main/src/agents/models/openai_responses.py
- opentelemetry-instrumentation-genai-openai 1.4b0, `response_extractors.py` and
  `patch_responses.py`:
  https://github.com/open-telemetry/opentelemetry-python-genai/tree/main/instrumentation/opentelemetry-instrumentation-genai-openai
- semantic-conventions-genai, `docs/openai/README.md`:
  https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/openai/README.md
