# ADR-0022: Amazon Bedrock through boto3, the Converse mock and values an API does not report

- Status: accepted
- Date: 2026-12-08, amended 2026-12-09 (recorded responses) and 2026-12-10 (bedrock-node,
  AWS_REGION)
- Amends: ADR-0013 (subjects), ADR-0018 (per-API truth), ADR-0021 (OBI's configuration)

## Context

Many applications reach models through a cloud provider's own API rather than the model
vendor's. Amazon Bedrock is called from Python with the AWS SDK, `boto3` (1.44.20, 2026-12-07),
on a `bedrock-runtime` client. The question for its users is the same as for the other subjects:
what telemetry do I get, natively and with each instrumentation, for one chat call?

Bedrock Runtime offers two ways to call a model: `InvokeModel` (`/model/{modelId}/invoke`), whose
body is the model vendor's own request format, and `Converse` (`/model/{modelId}/converse`), one
request and response format for every model that supports messages. AWS's documentation presents
Converse as the API to write code against once and switch models with; each instrumentation
supports both.

Facts checked on 2026-12-08 (sources in `subjects/bedrock-python/subject.toml` and below):

- **The protocol.** Bedrock Runtime is an AWS rest-json service. botocore ships its
  machine-readable model (`botocore/data/bedrock-runtime/2023-09-30/service-2.json`). A
  `ConverseResponse` has `output.message`, `stopReason`, `usage` (`inputTokens`, `outputTokens`,
  `totalTokens`, optional `cacheReadInputTokens`, `cacheWriteInputTokens`, `cacheDetails`),
  `metrics.latencyMs` and optional fields for guardrails, performance and service tier. It has
  **no response id and no response model**. `ThrottlingException` has HTTP status 429. Errors
  are an `x-amzn-ErrorType` header and `{"message": ...}`; every reply has `x-amzn-RequestId`.
  Responses recorded from the real API by the OpenTelemetry project's instrumentations show
  that, and no `X-Amzn-Bedrock-*` token-count header on Converse.
- **Cached tokens.** "`inputTokens` represents only the non-cached input tokens"; the total input
  is `inputTokens + cacheReadInputTokens + cacheWriteInputTokens` (prompt caching guide).
  semconv 1.41.0 asks `gen_ai.usage.input_tokens` to include cached tokens, as for Anthropic.
- **The conventions.** semconv 1.41.0's Bedrock page sets `gen_ai.provider.name` to
  `aws.bedrock` and says nothing Bedrock-specific about response id, response model or finish
  reasons.
- **Instrumentation.** boto3 and botocore have no telemetry. The OpenTelemetry project has two
  packages that instrument Bedrock: `opentelemetry-instrumentation-genai-bedrock` 1.3b0
  (opentelemetry-python-genai, on `opentelemetry-util-genai`) and the Bedrock extension of
  `opentelemetry-instrumentation-botocore` 0.67b1 (opentelemetry-python-contrib), which
  `opentelemetry-bootstrap` installs for botocore. AWS's `aws-opentelemetry-distro` 0.24.0 is
  a distribution of the project's packages (below).
- **OBI** v1.0.0 (`pkg/ebpf/common/http/bedrock.go`) recognises Bedrock by the
  `X-Amzn-Bedrock-Input-Token-Count` response header (InvokeModel's) or a
  `bedrock-runtime…amazonaws.com` host, and over HTTP/2 by an InvokeModel body for Anthropic
  models. Its model comes from the URL path.

## Decision

### The subject

`bedrock-python`: `boto3` 1.44.20, calling **Converse**, non-streamed, with model
**`amazon.nova-micro-v1:0`**, in `us-east-1`.

- Converse because it is the API AWS recommends for chat and the one that is the same whatever
  the model, so the result describes Bedrock rather than one model vendor's body format behind
  it. InvokeModel is a separate interaction (a different body per model family) and would be
  its own API document and subject if wanted.
- The model id is one that exists: Amazon's own Nova Micro, active, with Converse and prompt
  caching, and callable on demand in `us-east-1` without an inference profile (AWS model card,
  2026-12-08). Current Claude models on Bedrock need a `us.`/`global.` inference profile id,
  and Nova 2 Lite is not offered in-region in `us-east-1`. A real id matters where software
  reads it: OBI takes the model from the path, and the instrumentations dispatch InvokeModel
  handling by model family. The mock does not care which id it is.
- The driver uses `boto3.client("bedrock-runtime")` with retries off
  (`retries={"mode": "standard", "total_max_attempts": 1}`), so a 429 is one request, and
  expects `ThrottlingException` (HTTP 429) for chat.error. Its chat.cached request is
  chat.basic's, as for the other subjects; the mock serves the cached usage.

### The wiring

The runner wires the subject with the SDK's own variables, as for the other APIs:
`AWS_ENDPOINT_URL_BEDROCK_RUNTIME=http://mock:8080` (botocore's per-service endpoint variable),
dummy `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, and `AWS_DEFAULT_REGION=us-east-1`. All
four are reserved. botocore signs every request with SigV4; the mock checks no signature, and
`HOME` stays the empty tmpfs, so no profile or credential file is read and no AWS endpoint is
contacted (the sandbox has no egress anyway).

### The mock

`canitrace.mock.bedrock_converse`, a pure core like the others with their request and reply
types, body limit and journal format:

- It serves `POST /model/{modelId}/converse`. The model is in the path, percent-encoded by the
  SDK (`amazon.nova-micro-v1%3A0`), so the server asks the protocol whether a request is for its
  operation instead of comparing one fixed route; a request for another model on that route is
  the script's `model_mismatch`, counted as a call, as a wrong model in the body is for the other
  APIs. `/converse-stream` is journaled as `stream_unsupported`.
- A success is a `ConverseResponse` with one text block, the scenario's stop reason, `usage` and
  `metrics.latencyMs` 1 (fixed). `inputTokens` leaves out the cached tokens, as Bedrock reports
  them; the cache counts appear only in chat.cached (read 1280, write 0), as in real responses
  without a cache point. `totalTokens` is the conventions' input plus output; whether Bedrock
  counts cached tokens in it is not documented and is checked when responses are recorded.
- The error scenario is a 429 `ThrottlingException` with the message AWS documents for it.
  Violations are `ResourceNotFoundException` (404, unknown route) and `ValidationException`
  (400, everything else), both exceptions Converse is modelled to raise.
- Replies carry `content-type` and a fixed, UUID-shaped `x-amzn-RequestId` per sequence number,
  and nothing that identifies Bedrock to OBI: Converse has no token-count headers, and the mock
  does not imitate InvokeModel's.
- The journal keeps the values of `user-agent` (boto3 and botocore versions) and
  `amz-sdk-request` (attempt and retry budget). The user agent's `m/` component lists the SDK
  features the call used; botocore builds it from a set, so the same call in two processes lists
  them in different orders, and the journal, which must be identical between repeats, sorts them. The SigV4 `authorization`, `x-amz-date`,
  `x-amz-security-token` and the random `amz-sdk-invocation-id` are recorded by name only.

Fidelity: **A**, boto3 1.44.20 (dev dependency) parses every reply into the true values and
raises `ThrottlingException`. **B**, every reply has the shape of the service model botocore
ships (only modelled members, required ones present, JSON types and enums), and every error is
one Converse is modelled to raise, with its modelled status; this is the machine-readable schema
Anthropic lacks. **C**, `tools/record_bedrock.py` records and redacts responses with credentials
from boto3's default chain (no new secret handling); none is recorded yet, so those tests skip.

### Values an API does not report

The scenarios' truth has `response_id` and `response_model`, and the rubric checks them on every
success. Converse has neither, so no telemetry can carry them; scoring them `missing` would blame
every layer for the API. ADR-0009 reserves `not_applicable` for exactly this, declared and
reviewed, never inferred. So:

- A scenario's truth may list keys its API does not report, `truth.unreported` (only
  `response_id` and `response_model`; widening it is a schema change, as for `equivalents`).
  An unreported key must be absent from the truth. The Bedrock documents list both.
- The rubric's check that every API's truth supplies every check's values (ADR-0018) accepts an
  unreported key in place of the value.
- A subject speaking that API declares the checks that need them `not_applicable`, with the
  reason. A test keeps every subject's declaration in step with its API's documents, and scoring
  refuses a check whose values are unreported unless it is declared, so a new subject cannot
  forget it. Scoring no longer requires truth values for declared checks.
- The site's "expected" column says the API does not report the value.

No other API's document changes, so no published result changes.

### The truth

`<id>.v1.aws.bedrock.converse.json`: the OpenAI documents' calls, operation and token
counts; provider `aws.bedrock`; request model `amazon.nova-micro-v1:0`; finish reason
`end_turn` (Bedrock's `stopReason`) with the equivalent `stop`, which
`opentelemetry-instrumentation-genai-bedrock` maps it to, on the same reasoning as ADR-0018;
`unreported` as above.

### Layers

- **L0**: boto3 as is, the OpenTelemetry SDK set up by the driver. It emits nothing.
- **No L1**: boto3 and botocore have no telemetry option. Their debug logging is turned on in
  code (`boto3.set_stream_logger`), not by a setting of the SDK, so there is nothing to turn on.
- **No L2**: `aws-opentelemetry-distro` 0.24.0 is AWS's distribution of OpenTelemetry Python,
  not an instrumentation of its own for Bedrock. Its Bedrock GenAI telemetry is
  `opentelemetry-instrumentation-botocore`, pinned at 0.66b2 (older than L3-auto's 0.67b1). Its
  own Bedrock patches add `aws.bedrock.*` attributes for agents, knowledge bases and guardrails,
  nothing for Converse. It pins the OpenTelemetry SDK at 1.45.2, below L0's 1.46.1, and defaults
  to X-Ray propagation and trace ids. Measuring it would measure the project's botocore
  extension a second time, one release behind, under AWS's configurator. If AWS ships GenAI
  instrumentation of its own, this is redone.
- **L3, two packages from one project.** ADR-0013's L3 is "an OpenTelemetry project
  instrumentation package", chosen by research, and deprecated or frozen packages are not
  measured: it describes what someone should pick today. The project's GenAI instrumentations
  moved to opentelemetry-python-genai and are built on `opentelemetry-util-genai`; that is
  where its Bedrock instrumentation is developed, so **L3 is
  `opentelemetry-instrumentation-genai-bedrock` 1.3b0**, run zero-code under
  `opentelemetry-instrument` with content capture off, like the other subjects' L3. The
  contrib botocore extension is neither deprecated nor frozen, but it is what the zero-code
  bundle installs, so it is measured there: **L3-auto** gets it from `opentelemetry-bootstrap`
  (`botocore` → `opentelemetry-instrumentation-botocore`), as shipped. The two layers therefore
  compare the project's two Bedrock instrumentations without a new layer id. Installing both in
  one layer would double every span (each wraps `BaseClient._make_api_call`); that is not a
  documented set-up and is not measured.
- **OBI**: L0 with OBI next to it, as for every Python subject.

### OBI's configuration

`genai.bedrock.enabled` is turned on next to OpenAI and Anthropic, for every subject: OBI's
configuration is one per runtime and has every provider the mocks speak on, as one deployment
would. It cannot change another subject's result, since its Bedrock detection needs a Bedrock
header or host that the other mocks never send; their committed results keep the configuration
they name in their manifests. For bedrock-python it is expected to recognise nothing: a Converse
call to the mock has neither the InvokeModel header nor an AWS host, and a Converse call to the
real API over HTTP/1.1 is recognised only by its host. That is the result, not a set-up error.

### Results on 2026-12-08

Docker Desktop, capability and conformance passes out of the scored checks (two checks per
success not applicable), summed over the three scenarios:

- L0 and OBI: 0 of 32 and 0 of 29. boto3 emits nothing. OBI exports an HTTP client span
  (`POST /model/*/converse`) and recognises no Bedrock call, as expected above; on chat.error
  its `error.type` (`429`) is on that non-call span, so the check fails.
- L3 (genai-bedrock): 30 of 32 and 27 of 29. Everything passes except chat.cached's input
  tokens: the span and the token-usage metric report Bedrock's `inputTokens` (30), without the
  1280 cached tokens it reports as `gen_ai.usage.cache_read.input_tokens`, where semconv 1.41.0
  says input tokens should include them.
- L3-auto (botocore 0.67b1): 30 of 32 and 20 of 29. The same input-token gap; the provider is
  named with the attribute semconv replaced in 1.37.0 (`gen_ai.system`), on spans and metrics,
  so `call.provider` and both metrics fail conformance; the finish reason is reported as is
  (`end_turn`). The bundle also installs the urllib3 instrumentation, but botocore's
  instrumentation suppresses the HTTP span under its own.

## Consequences

- A provider whose API lacks a value the rubric asks for is handled by data (`unreported`) and
  a reviewed declaration, not by loosening the rubric or by results that blame the subject.
- Scores of bedrock-python are over two fewer checks per successful scenario than other
  subjects'; the site shows them as not applicable.
- Fidelity C for Bedrock is outstanding until a maintainer records responses with AWS
  credentials; `totalTokens` with cached tokens and undeclared `usage` members are what to check.
- Adding InvokeModel later is a new API document and probably a new subject, not a change to
  this one.

## Amendment, 2026-12-09: what the recorded responses showed

Responses recorded from `amazon.nova-micro-v1:0` in `us-east-1` (fidelity C,
`tests/fixtures/bedrock/recorded/`: chat.basic 200, chat.cached 200, chat.error 400) settle the
open questions:

- `usage.totalTokens` counts the cached tokens: `inputTokens + cacheReadInputTokens +
  cacheWriteInputTokens + outputTokens` (5 + 6001 + 0 + 17 = 6023). The mock already did so.
- `usage` has members botocore 1.44.20's service model does not declare: `serverToolUsage: {}`
  on every success, and, with a cache point, the cache counts a second time as
  `cacheReadInputTokenCount` and `cacheWriteInputTokenCount`. The mock now serves them, so that
  its bytes have the real structure. Fidelity B accepts these three members, with the JSON
  types recorded, and no other undeclared one. botocore's parser drops undeclared members, so
  boto3, and every instrumentation that reads boto3's parsed response, sees exactly what it saw
  before; only a reader of the raw bytes (OBI) could notice, and OBI does not recognise the
  mock as Bedrock (ADR-0021's 2026-12-08 amendment).
- The 400 for an unknown model carries `x-amzn-ErrorType`, a body with only `message`, and
  `x-amzn-RequestId`, as the mock's errors do. The recorder kept header names only, so the
  value is inferred, not seen: `ValidationException` is the only error Converse is modelled to
  raise with status 400. The recorder now keeps the exception name from that header
  (`error_type`), to be seen at the next recording.
- A success's headers are `content-type`, `content-length`, `date`, `x-amzn-requestid` and
  `connection`, with no `X-Amzn-Bedrock-*` header, as the cassettes showed.

Nothing in the recordings identifies the account: error messages and generated text are
redacted, header values are not kept. `tests/test_recordings_privacy.py` checks every recording
for account ids, ARNs and other identifying values.

## Amendment, 2026-12-10: a second Converse subject, and AWS_REGION

`bedrock-node` (ADR-0026's 2026-12-10 amendment) calls the same mock with the AWS SDK for
JavaScript v3: same model, call, scenarios, truth and `not_applicable` declarations. The mock is
unchanged. The JavaScript SDK reads the region from `AWS_REGION`, not `AWS_DEFAULT_REGION`, so
the wiring above now also sets `AWS_REGION=us-east-1` (reserved like the others); boto3 is given
the region it had, so bedrock-python's results stand. Its client defaults to HTTP/2, which the
mock does not speak; the driver gives it the SDK's HTTP/1.1 handler, as that amendment explains.
