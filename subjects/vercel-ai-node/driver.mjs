// Driver for vercel-ai-node: runs one canitrace scenario against the mock (ADR-0013, ADR-0026,
// ADR-0028).
//
// One non-streamed `generateText` per scenario with an OpenAI chat model from @ai-sdk/openai,
// `openai.chat(model)`: the Chat Completions API (POST /v1/chat/completions), which the mock
// speaks (ADR-0011), as langchain-python and pydantic-ai-python call it. The provider's default,
// `openai(model)`, is the Responses API, which the mock does not serve. `maxRetries: 0` turns
// off the AI SDK's two default retries, so a 429 stays one request. The sandbox wiring comes
// from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock, read by @ai-sdk/openai),
// OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL
// (what to do) and CANITRACE_LAYER (baked into the image). The pipeline check, the exit codes and
// the flush at exit are shared with the other Node.js drivers (./canitrace-driver.mjs, from
// subjects/_shared/node).
//
// Each layer's set-up is declared in subject.toml (ADR-0029): its start command preloads it before
// the driver runs, as an application loads its telemetry first (`node --import`). The driver only
// checks it took effect, and imports the AI SDK only then, so an instrumentation can hook the
// import.
//
// - L0 preloads the application's telemetry set-up (subjects/_shared/node/telemetry.mjs): the
//   OpenTelemetry SDK with OTLP export, and nothing else. The AI SDK's telemetry goes only to
//   integrations registered with it, and none is: the driver checks that none is.
// - L2 is L0 plus the AI SDK's own OpenTelemetry integration, @ai-sdk/otel, registered as its
//   README and the AI SDK's telemetry documentation show, `registerTelemetry(new
//   OpenTelemetry())`, default settings (L2/telemetry.mjs). It uses the global tracer and meter
//   providers the SDK installs. The driver checks that it is the one registered integration.
// - L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), preloaded with
//   `node --import` and OpenTelemetry's ESM loader hook. The driver checks only the SDK: which
//   instrumentations the bundle brings is what is measured.

import {
  PROMPT,
  SetupError,
  pipeline,
  report,
  run,
  zeroCodeBundle,
} from "./canitrace-driver.mjs";

const TIMEOUT_MILLIS = 30_000;
let ai;

/** The AI SDK, imported once the layer is set up. */
async function aiSdk() {
  ai ??= await import("ai");
  return ai;
}

/** The telemetry integrations registered with the AI SDK (its documented global). */
function integrations() {
  return globalThis.AI_SDK_TELEMETRY_INTEGRATIONS ?? [];
}

/** L0: the application's SDK; no telemetry integration registered with the AI SDK. */
async function native() {
  const telemetry = pipeline();
  await aiSdk();
  if (integrations().length !== 0) {
    throw new SetupError("a telemetry integration is registered with the AI SDK");
  }
  return telemetry;
}

/** L2: L0 plus the AI SDK's OpenTelemetry integration, registered with default settings. */
async function vendor() {
  const telemetry = pipeline();
  const { OpenTelemetry } = await import("@ai-sdk/otel");
  await aiSdk();
  const registered = integrations();
  if (registered.length !== 1 || !(registered[0] instanceof OpenTelemetry)) {
    throw new SetupError("@ai-sdk/otel's OpenTelemetry is not the registered integration");
  }
  return telemetry;
}

/** L3-auto: the SDK the zero-code bundle set up, whatever it instruments. */
async function zeroCode() {
  const telemetry = zeroCodeBundle();
  await aiSdk();
  return telemetry;
}

async function generate(model) {
  const { generateText } = await aiSdk();
  const { openai } = await import("@ai-sdk/openai");
  return generateText({
    model: openai.chat(model),
    prompt: PROMPT,
    maxRetries: 0,
    abortSignal: AbortSignal.timeout(TIMEOUT_MILLIS),
  });
}

async function chat(model) {
  const result = await generate(model);
  report({
    outcome: "completed",
    id: result.response.id,
    model: result.response.modelId,
    finish_reason: result.finishReason,
    input_tokens: result.usage.inputTokens,
    cache_read_input_tokens: result.usage.inputTokenDetails?.cacheReadTokens,
    output_tokens: result.usage.outputTokens,
  });
  return 0;
}

async function chatRateLimited(model) {
  const { APICallError } = await aiSdk();
  try {
    await generate(model);
  } catch (error) {
    if (APICallError.isInstance(error) && error.statusCode === 429) {
      report({ outcome: "rate_limited", status: error.statusCode, error: error.name });
      return 0;
    }
    throw error;
  }
  report({ outcome: "unexpected_success" });
  return 1;
}

const LAYERS = { L0: native, L2: vendor, "L3-auto": zeroCode };
const SCENARIOS = { "chat.basic": chat, "chat.cached": chat, "chat.error": chatRateLimited };

run(LAYERS, SCENARIOS);
