# ADR-0023: The Gemini API through the Google GenAI SDK, and an instrumentation that declines the SDK

- Status: accepted
- Date: 2026-12-09
- Amends: ADR-0013 (subjects), ADR-0018 (per-API truth), ADR-0021 (OBI's configuration)

## Context

Google's models are called from Python with the Google GenAI SDK, `google-genai` (3.8.0,
2026-12-08), which speaks both the Gemini Developer API (`generativelanguage.googleapis.com`,
an API key) and Vertex AI. Its predecessors are retired: `google-generativeai` is marked
Inactive on PyPI, and the GenAI modules of the Vertex AI SDK (`vertexai.generative_models` in
`google-cloud-aiplatform` 2.11.0) warn that they are "deprecated as of June 24, 2025 and will be
removed on June 24, 2026" and point to `google-genai`. The question for its users is the same as
for the other subjects: what telemetry do I get, natively and with each instrumentation, for one
call?

Facts checked on 2026-12-08 (sources in `subjects/gemini-python/subject.toml`,
`tests/fixtures/gemini/README.md` and below):

- **The protocol.** `client.models.generate_content` on a Gemini API client sends
  `POST {base}/v1/models/{model}:generateContent` (API version `v1` by default in 3.8.0;
  `GOOGLE_GENAI_API_VERSION` changes it), the key in `x-goog-api-key`, over `httpx2`. The
  base URL comes from `HttpOptions(base_url=...)` or, failing that, the `GOOGLE_GEMINI_BASE_URL`
  environment variable (`google/genai/_base_url.py`), the key from `GOOGLE_API_KEY` or
  `GEMINI_API_KEY`. The SDK does not retry unless `HttpRetryOptions` are given.
- **The response.** Google publishes the API's discovery document, a machine-readable
  description. `GenerateContentResponse` has `candidates` (`content`, `finishReason`, `index`,
  ...), `usageMetadata`, `modelVersion` and `responseId`. `finishReason` for a normal end is
  `STOP`. A success carries an `x-gemini-service-tier` header (`standard` when no tier is
  asked for) and `usageMetadata.serviceTier`. Errors are Google's JSON error envelope
  `{"error": {"code", "message", "status"}}` (AIP-193), 429 `RESOURCE_EXHAUSTED` for quota.
- **Cached tokens.** Implicit context caching is on by default for Gemini 2.5 and newer: a
  request whose prefix matches a recent one is served partly from the cache, with no request
  change, and the response reports `cachedContentTokenCount`. `promptTokenCount` "is still the
  total effective prompt size", so it already includes the cached tokens, as semconv 1.41.0's
  `gen_ai.usage.input_tokens` asks ("SHOULD include all types of input tokens, including cached
  tokens"). Unlike Anthropic and Bedrock, nothing has to be added.
- **The conventions.** semconv 1.41.0 names the provider `gcp.gemini` ("Used when accessing the
  'generativelanguage.googleapis.com' endpoint") and has the operation `generate_content`
  ("Multimodal content generation operation such as Gemini Generate Content"). It has no
  Gemini page, so nothing specific on finish reasons. The OpenTelemetry project's instrumentation
  and OBI both report `generate_content`, and neither reports `chat` for this API.
- **Instrumentation.** `google-genai` has no telemetry and no telemetry setting (no import of
  OpenTelemetry; standard library loggers configured in code). Google publishes no
  instrumentation of its own; its Cloud documentation installs the OpenTelemetry project's
  `opentelemetry-instrumentation-google-genai` 1.3b0 (2026-10-23, opentelemetry-python-genai).
  That release declares `google-genai >= 1.32.0, < 3` (its `_instruments` and
  `instrumentation_dependencies()`). google-genai 3.0.0 came out on 2026-11-06. `main` widened
  the range to `< 4` (#1068, merged 2026-11-14) but no release has it (issue #1148, open).
- **The zero-code bundle.** `opentelemetry-bootstrap` 0.67b1 has no row for `google-genai`; it
  maps `httpx2` to `opentelemetry-instrumentation-httpx` and `requests` (a dependency of
  `google-auth`) to the requests instrumentation.
- **OBI** v1.0.0 (`pkg/ebpf/common/http/gemini.go`) recognises the Gemini API by the
  `X-Gemini-Service-Tier` response header (any value), a `generativelanguage.googleapis.com` or
  `aiplatform.googleapis.com` host with a model path, or, over HTTP/2, a `/v1beta/models/` path
  with a `gemini*` model. Its model comes from the path, its operation from the method after the
  colon (`generateContent` becomes `generate_content`), its provider is `gcp.gemini`, and it
  reports the finish reason as sent (`STOP`). Payload extraction needs `genai.gemini.enabled`.

## Decision

### The subject

`gemini-python`: `google-genai` 3.8.0, a Gemini Developer API client, one non-streamed
`client.models.generate_content` with `max_output_tokens` 64 and
`HttpRetryOptions(attempts=1)` (the default is no retries too; the option makes it explicit), with
model **`gemini-3.5-flash-lite`**. It expects `errors.ClientError` with code 429 and status
`RESOURCE_EXHAUSTED` for chat.error.

- The Developer API, not Vertex AI: it is what the SDK's API-key quick start uses, and it needs
  no project, location or OAuth credentials in the sandbox. Vertex AI through the same SDK is a
  different API (`aiplatform.googleapis.com`, `gcp.vertex_ai`) and would be its own API document.
- The model id is one that exists: Gemini 3.5 Flash-Lite, stable, released 2026-07-21, no
  shutdown announced (Google's models and deprecations pages, 2026-12-08). OBI takes the model
  from the path, so a real id matters there; the mock does not care.
- **chat.cached sends chat.basic's request**, as for every other subject, and the mock serves
  the cached usage: this is implicit caching, which needs no change to the request. Explicit
  caching (`caches.create`, then `cached_content` on the request) would add a second call and
  route to the scenario, whose truth is one call, and is a different interaction from the one
  the other APIs' chat.cached describes. The recorder makes a real implicit cache hit with a
  long prefix sent until a response reports cached tokens.

### The wiring

The runner wires the subject with the SDK's own variables: `GOOGLE_GEMINI_BASE_URL=http://mock:8080`
(the SDK appends `/v1/models/...`) and a dummy `GEMINI_API_KEY`. Both are reserved, and so are
`GOOGLE_API_KEY` (which the SDK prefers over `GEMINI_API_KEY`), `GOOGLE_GENAI_API_VERSION` and
`GOOGLE_GENAI_USE_VERTEXAI`, so that no layer's configuration can point the SDK elsewhere. The
driver passes no base URL in code.

### The mock

`canitrace.mock.gemini_generate_content`, a pure core like the others, with their request and
reply types, body limit and journal format. API id `gcp.gemini.generate_content` (the
conventions' provider, then the operation, as `aws.bedrock.converse`).

- It serves `POST /v1/models/{model}:generateContent` for any model; a request for another model
  on that route is the script's `model_mismatch` (404 `NOT_FOUND`, as the real API answers an
  unknown model), counted as a call. `:streamGenerateContent` is journaled as
  `stream_unsupported`. The query string is ignored, as for every API. `v1beta` is not served:
  the SDK speaks `v1`.
- A success is a `GenerateContentResponse`: one candidate with one text part, role `model`,
  the scenario's finish reason and `index` 0; `usageMetadata` with `promptTokenCount` (the
  conventions' input count, cached tokens included), `candidatesTokenCount`, `totalTokenCount`,
  `promptTokensDetails` (text) and `serviceTier` `standard`, plus `cachedContentTokenCount` and
  `cacheTokensDetails` only in chat.cached; `modelVersion` and `responseId` from the truth. No
  `thoughtsTokenCount`: whether the real API reports thinking for the subject's request is
  checked when responses are recorded.
- Replies carry `content-type: application/json; charset=UTF-8`; a success also
  `x-gemini-service-tier: standard`, as the real API's do. Whether real errors carry it is not
  documented, so errors do not. The 429 body is
  `{"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).",
  "status": "RESOURCE_EXHAUSTED"}}`. Violations are 404 `NOT_FOUND` (unknown route, other model)
  and 400 `INVALID_ARGUMENT` (everything else).
- The journal keeps the values of `user-agent` and `x-goog-api-client` (the SDK's version and
  Python's). `x-goog-api-key`, any `authorization` and the trace context are recorded by name
  only.

Fidelity: **A**, `google-genai` 3.8.0 (dev dependency) parses every reply into the true values
and raises `ClientError` (429, `RESOURCE_EXHAUSTED`) after one request. **B**, every success has
the shape the discovery document (`v1`, revision 20261208, extract in `tests/fixtures/gemini/`,
generated by `tools/extract_gemini_schemas.py`) gives `GenerateContentResponse`: only described
fields, JSON types (64-bit integers as strings, Google's JSON mapping), enums; every error is the
AIP-193 envelope around the document's `Status`, its `status` canonical for its HTTP code.
Discovery documents mark no field required, so B cannot ask for one. **C**,
`tools/record_gemini.py` records and redacts responses with a key read like the other
recorders' (`GEMINI_API_KEY`, environment or the private key file); none is recorded yet, so
those tests skip.

### The truth

`<id>.v1.gcp.gemini.generate_content.json`: the OpenAI documents' calls and token counts;
operation **`generate_content`**; provider `gcp.gemini`; request and response model
`gemini-3.5-flash-lite` (the real API's `modelVersion` echoes the requested id, so a layer that
copied the request model would also pass `call.response_model`; that is the API, not a gap in
the check); response ids `canitrace-<scenario>-1`; finish reason `STOP` with the equivalent
`stop`, which the OpenTelemetry instrumentation reports (it lowercases the enum), on ADR-0018's
reasoning. The operation is a truth value (ADR-0018), so the rubric is unchanged: the call span
is a span whose `gen_ai.operation.name`, if any, is `generate_content`. The Gemini API reports
every value the rubric asks for: no `unreported`, nothing declared not applicable.

### Layers

- **L0**: google-genai as is, the OpenTelemetry SDK set up by the driver. It emits nothing.
- **No L1**: no telemetry option; its logging is configured in code, not by a setting of the
  SDK.
- **No L2**: Google publishes no instrumentation of its own for the SDK. Third-party packages
  (OpenInference, OpenLLMetry's `opentelemetry-instrumentation-google-generativeai`, traceAI)
  are L4 and not measured.
- **L3: `opentelemetry-instrumentation-google-genai` 1.3b0, measured as released, although it
  declines this SDK.** It is the OpenTelemetry project's instrumentation for the SDK, run
  zero-code as its documentation shows, with content capture off, like every L3. Under
  `opentelemetry-instrument` the distro finds the dependency conflict and skips it (it says so on
  stderr); a manual `instrument()` would log the conflict and do nothing. So L3 emits nothing.
  Alternatives rejected: pinning the subject to `google-genai` 2.x would measure an SDK nobody
  should start with; installing the instrumentation from `main` is not a release and has no
  hashed wheel; forcing it with `skip_dep_check` is not a documented set-up. ADR-0013's driver
  rule ("checks that the instrumentation is active, exit 3 otherwise") exists to catch set-up
  errors of the harness. The driver keeps it, with one exception: it goes ahead when the
  instrumentation is installed but not active **and** `get_dist_dependency_conflicts` names
  `google-genai` as the reason; any other inactive instrumentation still exits 3. A docker test
  requires the conflict on stderr in every L3 run. When a release supports google-genai 3, the
  lock moves, the exception is no longer taken, and L3 is measured again.
- **L3-auto**: the bundle as shipped. With nothing for google-genai it gives the httpx2 client
  span of `opentelemetry-instrumentation-httpx` (old HTTP attributes) and HTTP metrics, no GenAI
  telemetry.
- **OBI**: L0 with OBI next to it, as for every Python subject.

### OBI's configuration

`genai.gemini.enabled` is turned on next to the other three providers, for every subject, as in
ADR-0022. It cannot change another subject's result: OBI's Gemini detection needs the
`x-gemini-service-tier` header, a Google API host, or an HTTP/2 `/v1beta/models/` path with a
`gemini*` model, which no other mock sends; their committed results keep the configuration their
manifests name.

### Results of a try run on 2026-12-09

Docker Desktop, one repeat per scenario (the docker tests' two repeats agree), capability and
conformance passes out of the scored checks, summed over the three scenarios:

- L0, L3 and L3-auto: 0 of 36 and 0 of 33. L3-auto's only span is an HTTP client span
  (`POST`, scope `opentelemetry.instrumentation.httpx`).
- OBI: 27 of 36 and 25 of 33, with nothing in the process. Every check of chat.basic and
  chat.cached passes, cached tokens and `STOP` included. The 429 carries no Gemini header, so
  OBI does not recognise it: its `error.type` (`429`) is on an HTTP span (`POST /v1/models/*`),
  and `error.type` fails.
- Verdict: OBI, decided by capability, runner-up L0 (tied with L3 and L3-auto at zero, decided
  by preference), not pre-release.

## Consequences

- A subject can now show that the OpenTelemetry project's released instrumentation does not
  cover the current SDK; the result says so instead of the catalogue silently picking an older
  SDK. The exception in the driver is narrow, tested and disappears with the next release.
- Gemini's results use the operation `generate_content`, so its span names and metric
  attributes differ from the chat APIs'; comparisons across providers are per scenario, as
  before.
- Fidelity C is outstanding until a maintainer records responses with a Gemini API key; thinking
  tokens, `modelVersion`, the service tier header on errors and the cached usage shape are what
  to check. If errors carry the header, OBI's error result changes and the mock follows.

## Amendment, 2026-12-09: what the recorded responses showed

Responses recorded from `gemini-3.5-flash-lite` on the `v1` API (fidelity C,
`tests/fixtures/gemini/recorded/`: chat.basic 200, chat.cached 200, chat.error 404) settle the
open questions:

- No `thoughtsTokenCount` for the subject's request: `totalTokenCount` is `promptTokenCount +
  candidatesTokenCount` (4 + 9 = 13). The mock, which reports no thinking, stays as it is.
- The text part carries a `thoughtSignature` even so. The mock's text part now carries a fixed
  one (base64, as the field is bytes); `google-genai` 3.8.0 reads it into
  `Part.thought_signature` and `response.text` is unchanged, without a warning.
- Errors do not carry `x-gemini-service-tier`: the 404 has no such header, the successes have it
  with `standard`. The mock already sent it on successes only, so OBI's handling of the mock's
  429 is unchanged.
- `modelVersion` is the requested model id. `chat.cached` (an implicit cache hit) has
  `promptTokenCount` 9006 including `cachedContentTokenCount` 6123, and `cacheTokensDetails` as
  a list of modality counts, the structure the mock serves.

The recorded error is a 404 `NOT_FOUND`, not the scenario's 429; that a 429 also lacks the
header is inferred from the 404, not seen.
