# ADR-0028: The Vercel AI SDK on Node.js (vercel-ai-node)

- Status: accepted
- Date: 2026-12-10
- Amends: ADR-0013 (subjects)

## Context

ADR-0026 made Node.js a subject runtime with one SDK, anthropic-node. A widely used GenAI
framework on Node.js is the Vercel AI SDK, the npm package `ai`, with one provider package per
model API. It is the first framework subject on Node.js, the counterpart of langchain-python and
pydantic-ai-python. Its telemetry changed shape in version 7: up to version 6, `ai` depended on
`@opentelemetry/api` and created spans itself when a call set `experimental_telemetry`; version 7
moved the OpenTelemetry code into a separate package. What "native" means for it has to be
decided again.

Facts, checked on 2026-12-10 against the npm registry, the published tarballs, the AI SDK's
telemetry documentation (https://ai-sdk.dev/v7/docs/ai-sdk-core/telemetry) and by running them
(sources in `subjects/vercel-ai-node/subject.toml`):

- **The packages.** `ai` 7.1.4 (2026-12-09, `latest`), `@ai-sdk/openai` 4.0.133 and
  `@ai-sdk/otel` 1.0.194, all published from the AI SDK's repository (github.com/vercel/ai,
  `packages/ai`, `packages/openai`, `packages/otel`). `@ai-sdk/otel` depends on exactly one
  `ai` version (7.1.4) and on `@opentelemetry/api` 1.9.1 exactly. `zod` is a peer dependency of
  `ai` and the provider; npm installs it (4.6.7).
- **`ai` itself has no OpenTelemetry code.** It does not depend on `@opentelemetry/api`. Its
  telemetry is a dispatcher: lifecycle events of `generateText`, `streamText`, tool calls and
  so on go to the telemetry integrations registered with `registerTelemetry()` (a global,
  `AI_SDK_TELEMETRY_INTEGRATIONS`) or given per call, and are published on the Node.js
  diagnostics channel `ai:telemetry` when that channel has subscribers. The per-call options
  (`isEnabled`, `recordInputs`, `recordOutputs`, all on by default, and `functionId`) configure
  only what integrations receive. With no integration registered and no subscriber, nothing is
  emitted. The package's other output is warnings to the console.
- **`@ai-sdk/otel`** exports `OpenTelemetry` and `LegacyOpenTelemetry`. Its README and the
  documentation register it once at start-up, `registerTelemetry(new OpenTelemetry())`; "once
  a telemetry integration is registered, supported AI SDK calls emit telemetry events by
  default". `OpenTelemetry` uses the global tracer provider (tracer `gen_ai`): an `invoke_agent
  <model>` root span, a `step <n>` span and a CLIENT `chat <model>` span per model call, with
  GenAI attributes, message content by default, and on the global meter provider a
  `gen_ai.client.inference.duration` histogram, which "a `TracerProvider` alone does not
  export". Its constructor options add supplemental attributes (usage details, provider
  metadata, headers and others), all off by default. `LegacyOpenTelemetry` emits the AI
  SDK-specific `ai.*` spans; the documentation recommends `OpenTelemetry` "for better
  compatibility with observability platforms".
- **`@ai-sdk/openai`.** `openai(model)`, the provider's default, calls the **Responses API**;
  `openai.chat(model)` calls Chat Completions (`POST {baseURL}/chat/completions`). The base URL
  and key come from `OPENAI_BASE_URL` and `OPENAI_API_KEY`. It calls the API with `fetch`, not
  with the `openai` package.
- **Nothing from the OpenTelemetry project.** opentelemetry-js-contrib has GenAI
  instrumentations for `openai`, `@openai/agents`, `@anthropic-ai/sdk` and LangChain, none for
  the AI SDK, and nothing subscribes to `ai:telemetry`. The zero-code bundle's `openai`
  instrumentation patches the `openai` package, which this subject does not load.
- **Third parties** build on `@ai-sdk/otel`: Arize's `@arizeai/openinference-vercel` 3.3.8 and
  Langfuse's `@langfuse/vercel-ai-sdk` 6.2.0.
- **`@vercel/otel`** 2.3.0, which the documentation's Next.js example calls before registering
  `@ai-sdk/otel`, sets up the OpenTelemetry SDK for Vercel deployments. It instruments nothing
  of the AI SDK, and its peer ranges (`@opentelemetry/sdk-metrics` <3, `sdk-logs` <0.300) exclude
  the application pipeline every Node.js subject has.

## Decision

### The subject

`vercel-ai-node`, package `ai` 7.1.4, runtime `node`, with `@ai-sdk/openai` 4.0.133 in every
layer. The provider is OpenAI's chat model through the OpenAI Chat Completions mock (ADR-0011),
the choice langchain-python and pydantic-ai-python made: the framework is what is measured, the
OpenAI mock and its scenarios exist, and the three frameworks then compare call for call. The
driver uses `openai.chat(model)`, because the provider's default is the Responses API, which the
mock does not speak; an application that targets Chat Completions does the same. The subject
declares no `api`, so it is `openai.chat_completions`.

The driver makes one non-streamed `generateText({ model: openai.chat(model), prompt, maxRetries:
0 })` per scenario, with a 30 second abort signal. `maxRetries: 0` turns off the AI SDK's two
retries so a 429 is one request; the error is then the provider's `APICallError` with status
429, unwrapped. It prints the same facts as the Python framework drivers.

### Layers

- **L0**: `ai` and the provider with default settings, the OpenTelemetry SDK started by the
  driver. No integration is registered, which the driver checks. It emits nothing.
- **No L1.** L1 is "native, all telemetry options turned on" (ADR-0009), and a native layer
  adds no package (ADR-0013). `ai` has no option that produces telemetry by itself: its
  telemetry options only configure integrations, and its OpenTelemetry integration is a package
  of its own. ADR-0013's LangSmith reasoning decides the case: had LangSmith's extra pulled in
  a package of the vendor's own, it would have been L2. pydantic-ai-python's L1 is different
  because Pydantic AI's instrumentation ships inside `pydantic-ai-slim`.
- **L2**: `@ai-sdk/otel` 1.0.194, the AI SDK vendor's own OpenTelemetry integration, set up as
  its README shows, `registerTelemetry(new OpenTelemetry())`, with default settings like every
  L2 and L3 (ADR-0013): inputs and outputs recorded (the AI SDK's default), supplemental
  attributes off. It uses the global providers the driver's `NodeSDK` installs; the driver checks
  that it is the one registered integration. npm nests its `@opentelemetry/api` 1.9.1 under it;
  the API keeps its providers in one versioned global that an older 1.x API reads, so it
  finds the driver's providers (the trial run's spans and metrics show it does).
  `LegacyOpenTelemetry` is not measured: the documentation recommends migrating from it to
  `OpenTelemetry`, and its spans are the AI SDK's own `ai.*` format.
  `@vercel/otel` is not an L2 either: it is a pipeline, not an instrumentation, and does not
  fit the pipeline every subject shares.
- **No L3**: the OpenTelemetry project has no AI SDK instrumentation.
- **L3-auto**: `@opentelemetry/auto-instrumentations-node` 0.84.1, started as anthropic-node's
  (ADR-0026), configuration `OTEL_SERVICE_NAME` only.
- **OBI**: L0 with OBI next to it, as for every subject.
- **L4 known, not measured**: OpenInference and Langfuse (above).

### Tests

`tests/sandbox/test_measure_vercel_ai_node.py` measures L0, L2 and L3-auto, two repeats per
scenario, against the golden `tests/fixtures/golden/measure/vercel-ai-node.json`; OBI is in
`test_measure_obi.py` as for every subject. Beyond the golden it requires: L0 exports nothing;
L2's spans come only from `gen_ai` and it exports traces and metrics but no logs; L3-auto's
spans come only from the bundle's `undici` and `net` instrumentations; every request reaches
`/v1/chat/completions` with no protocol violation, and carries `traceparent` only in L3-auto.

### Results of a try run on 2026-12-10

Docker Desktop, the docker tests' two repeats per scenario (golden
`tests/fixtures/golden/measure/vercel-ai-node.json`) and a one-repeat trial of every layer and
scenario with the same outcomes; capability and conformance passes out of the scored checks,
summed over the three scenarios:

- L0 and L3-auto: 0 of 36 and 0 of 33. L0 exports nothing at all. L3-auto exports the bundle's
  undici span for the fetch (`POST`, with `error.type` `429` on chat.error, which fails
  `error.type` because it is not a call span), a `net` span, HTTP and runtime metrics, and no
  GenAI telemetry. Only L3-auto's requests carry `traceparent`: the AI SDK propagates nothing.
- L2: 33 of 36 and 27 of 33. Three spans per call (`invoke_agent mock-chat`, `step 1`, CLIENT
  `chat mock-chat`, all scope `gen_ai`); the `chat` span passes name, kind, provider `openai`,
  operation, models, response id, finish reasons and token counts with cache reads, and on
  chat.error an error status with an exception event and `http.response.status_code` 429, but
  no `error.type` (missing). The duration histogram is `gen_ai.client.inference.duration`, which
  the rubric lists as an alias of `gen_ai.client.operation.duration` from
  semantic-conventions-genai 0.1.0 (capability pass, conformance missing);
  there is no token usage metric. Message content (`gen_ai.input.messages`,
  `gen_ai.output.messages`) is recorded by default, where the conventions make it opt-in, and
  the `chat` span carries the response time as a span attribute,
  `gen_ai.client.operation.duration`, a metric's name.
- OBI: 36 of 36 and 33 of 33: the mock's `openai-*` headers identify the call, and nothing else
  in the process makes a call span, so `span.single` passes.

## Consequences

- The Node.js catalogue has its first framework; the AI SDK's results compare call for call
  with langchain-python's and pydantic-ai-python's on the same mock.
- A framework whose OpenTelemetry code is a separate vendor package has no L1 and an L2; L0
  records that an application without the integration gets no telemetry at all.
- `ai` and `@ai-sdk/otel` release together, often several times a day, and `@ai-sdk/otel` pins
  one `ai` version: the subject's pins move together, and a refresh re-measures every layer.
- If the AI SDK moves OpenTelemetry back into `ai`, or the OpenTelemetry project ships an
  instrumentation (for example a subscriber to `ai:telemetry`), the layers are researched again.
