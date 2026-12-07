# ADR-0011: The OpenAI Chat Completions mock

- Status: accepted
- Date: 2026-12-07

## Context

ADR-0004 makes the mock model ours and the ground truth for scoring. ADR-0010 puts the true values
in the scenario documents. The first protocol is OpenAI Chat Completions, which most SDKs and
frameworks can speak.

## Decision

### Behaviour

- `canitrace.mock` serves one scenario per process. It uses only the standard library, and its
  pure core (`openai_chat.respond`) maps a request to a reply and a journal entry with no I/O
  and no clock. The same scenario and request always give the same bytes.
- It serves exactly `POST /v1/chat/completions`. A successful reply carries the scenario's
  response id, response model, finish reason and token usage. Cached tokens go in
  `usage.prompt_tokens_details.cached_tokens` and are included in `prompt_tokens`, as the real
  API reports them. `created` and the content are fixed. A scenario with `error` answers HTTP 429
  in OpenAI's error shape.
- A request that breaks the script gets an OpenAI-shaped 4xx and is recorded as a **violation**:
  an unknown route, a body over 1 MiB, invalid JSON, a different model, no messages, streaming
  (not scripted yet), or more chat requests than the scenario's `calls`. Only requests to the
  served route count against `calls`, so a client that probes another path first still gets its
  scripted answer. A violation is evidence that the driver or the subject did something
  unexpected; it is never silently tolerated.
- The run manifest's `mock.script_sha256` is the digest of the scenario document. `mock.version`
  is the canitrace version.

### Journal

One canonical JSON line per request, appended and flushed before the reply is sent, numbered by
a strictly ordered `seq`. It holds:

- the method and path;
- the request body's SHA-256, model, message count and stream flag;
- the response status and SHA-256;
- whether the request was expected, and the violation if any.

It records the names of all headers but the values of only `user-agent` and `x-stainless-*`.
Those identify the client and SDK version. Authorization, API keys and cookies are never written;
a test sends a canary key and asserts it never reaches the journal. The journal has no
timestamps, so it is deterministic and its digest is stable across repeats.

### Process

The CLI (`python -m canitrace.mock`) binds to 127.0.0.1 by default. It writes a ready file
atomically, with the URL, script digest and mock version, so a runner can wait for it, and it
stops cleanly on SIGTERM.

### Fidelity

- **A, the official SDK.** The `openai` Python SDK (a pinned dev dependency) calls the mock for
  each scenario and must parse the true values, including cached tokens, and raise
  `RateLimitError` for the error scenario.
- **B, the published schema.** Every reply, errors included, validates against
  `CreateChatCompletionResponse` or `ErrorResponse` from OpenAI's published OpenAPI document. The
  extract is pinned to a commit and the source file's SHA-256. A tool generates it, and how to
  regenerate it is documented in `tests/fixtures/openai/README.md`.
- **C, recorded responses**, as ADR-0004 asks. A maintainer runs `tools/record_openai.py` with
  a real API key, and the tool redacts ids, fingerprints, timestamps and generated text before
  writing. Every mock reply must have the same structure (keys and value types) as its
  recording. The error recording is a 404 for an unknown model, because a real 429 cannot be
  triggered on purpose, so it pins the error envelope only. The first recording (2026-12-07)
  also confirmed that `prompt_tokens` includes cached tokens.

## Consequences

- Scores rest on a mock whose behaviour is pinned by tests, by the provider's own SDK and by the
  provider's published schema.
- Streaming, tool calls and other providers are separate, deliberate additions, each with its own
  scenarios and fidelity tests.
- The live API is checked only when a maintainer re-records, so drift between recordings is
  caught by the published schema and SDK first.
