// Driver for vercel-ai-node: runs one canitrace scenario against the mock (ADR-0013, ADR-0026,
// ADR-0028).
//
// One non-streamed `generateText` per model call with an OpenAI chat model from @ai-sdk/openai,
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
  AGENT_NAME,
  AGENT_PROMPT,
  CITY_SCHEMA,
  PROMPT,
  SetupError,
  TIME_DESCRIPTION,
  TOOL_PROMPT,
  WEATHER_DESCRIPTION,
  pipeline,
  report,
  run,
  runTool,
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

/** The scenarios' tools in the AI SDK's `tool()` form, run by the AI SDK. */
async function tools(...names) {
  const { jsonSchema, tool } = await aiSdk();
  const descriptions = { get_weather: WEATHER_DESCRIPTION, get_time: TIME_DESCRIPTION };
  return Object.fromEntries(
    names.map((name) => [
      name,
      tool({
        description: descriptions[name],
        inputSchema: jsonSchema(CITY_SCHEMA),
        execute: async (input) => runTool(name, input),
      }),
    ]),
  );
}

/**
 * tool.call: one tool round trip through the AI SDK's tool calling: `generateText` with a tool
 * that has `execute`, and `stopWhen: isStepCount(2)` (the default is one step), so the SDK runs
 * the tool and calls the model once more with its result. The tools go on every request.
 */
async function toolCall(model) {
  const { generateText, isStepCount } = await aiSdk();
  const { openai } = await import("@ai-sdk/openai");
  const result = await generateText({
    model: openai.chat(model),
    prompt: TOOL_PROMPT,
    tools: await tools("get_weather"),
    stopWhen: isStepCount(2),
    maxRetries: 0,
    abortSignal: AbortSignal.timeout(TIMEOUT_MILLIS),
  });
  const finishReasons = result.steps.map((step) => step.finishReason);
  const toolResults = result.steps.flatMap((step) => step.toolResults).length;
  report({ outcome: "completed", finish_reasons: finishReasons, tool_results: toolResults });
  return finishReasons.join() === "tool-calls,stop" && toolResults === 1 ? 0 : 1;
}

/**
 * agent.loop: the AI SDK's agent, `ToolLoopAgent`, with both tools, run once with
 * `agent.generate()`. Its id is weather_agent; its telemetry `functionId` is weather_agent too,
 * since that is what the AI SDK's telemetry reports as the agent's name (the agent's id is not
 * passed to telemetry; @ai-sdk/otel 1.0.194 sets gen_ai.agent.name from functionId).
 */
async function agentLoop(model) {
  const { ToolLoopAgent } = await aiSdk();
  const { openai } = await import("@ai-sdk/openai");
  const agent = new ToolLoopAgent({
    id: AGENT_NAME,
    model: openai.chat(model),
    tools: await tools("get_weather", "get_time"),
    telemetry: { functionId: AGENT_NAME },
    maxRetries: 0,
  });
  const result = await agent.generate({
    prompt: AGENT_PROMPT,
    abortSignal: AbortSignal.timeout(TIMEOUT_MILLIS),
  });
  const finishReasons = result.steps.map((step) => step.finishReason);
  const called = result.steps.flatMap((step) => step.toolCalls.map((call) => call.toolName));
  report({ outcome: "completed", finish_reasons: finishReasons, tools_called: called });
  return called.join() === "get_weather,get_time" && finishReasons.length === 3 ? 0 : 1;
}

const LAYERS = { L0: native, L2: vendor, "L3-auto": zeroCode };
const SCENARIOS = {
  "agent.loop": agentLoop,
  "chat.basic": chat,
  "chat.cached": chat,
  "chat.error": chatRateLimited,
  "tool.call": toolCall,
};

run(LAYERS, SCENARIOS);
