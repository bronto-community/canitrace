// Driver for openai-agents-node: runs one canitrace scenario against the mock (ADR-0011,
// ADR-0013, ADR-0026).
//
// One `run(agent, prompt)` per scenario with an `Agent` whose model is an
// `OpenAIChatCompletionsModel`. The OpenAI Agents SDK calls the Responses API by default and the
// mock speaks Chat Completions only (ADR-0011), so the driver passes the SDK's Chat Completions
// model class (`setOpenAIAPI("chat_completions")` is the same switch). The client is built here,
// with `maxRetries: 0` so a 429 stays one request, and its base URL is the mock's
// (OPENAI_BASE_URL). The sandbox wiring comes from the environment: OPENAI_BASE_URL and
// OPENAI_API_KEY (the mock), OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and
// CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the image). The pipeline
// check, the exit codes and the flush at exit are shared with the other Node.js drivers
// (./canitrace-driver.mjs, from subjects/_shared/node).
//
// The tool scenarios (ADR-0033) use the SDK's own tool API: `tool()` with a zod schema.
// `agent.loop` is an `Agent` named weather_agent with both tools, run by `run`, which loops until
// the model answers (`agent_entrypoint` is the default, agent).
//
// Each layer's set-up is declared in subject.toml (ADR-0029): its start command preloads it before
// the driver runs, as an application loads its telemetry first (`node --import`). The driver only
// checks it took effect, and imports the SDK only then, so an instrumentation can hook the import.
//
// - L0 preloads the application's telemetry set-up (subjects/_shared/node/telemetry.mjs): the
//   OpenTelemetry SDK with OTLP export. The SDK's own tracing, whose default exporter sends traces
//   to OpenAI, is switched off in the layer's configuration (OPENAI_AGENTS_DISABLE_TRACING), so
//   nothing leaves the sandbox. It has no OpenTelemetry output.
// - L3 is L0 plus the OpenTelemetry project's OpenAI Agents and OpenAI instrumentations,
//   registered as their READMEs show (L3/telemetry.mjs), with OpenTelemetry's ESM loader hook.
//   The SDK's tracing stays on (the agents instrumentation is a trace processor) with its OpenAI
//   exporter replaced (`disableOpenAITraceExport`). The OpenAI instrumentation's release patches
//   only openai >=4.19.0 <7, and the SDK needs openai 7, so it declines this SDK; the driver goes
//   ahead unpatched only for that declared range (ADR-0023, ADR-0026). The driver checks the
//   agents instrumentation is in place.
// - L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), preloaded with
//   `node --import` and the same loader hook. The driver checks only the SDK: which
//   instrumentations the bundle brings is what is measured.

import { z } from "zod";
import {
  AGENT_NAME,
  AGENT_PROMPT,
  PROMPT,
  SetupError,
  TIME_DESCRIPTION,
  TOOL_PROMPT,
  WEATHER_DESCRIPTION,
  pipeline,
  report,
  run as runDriver,
  runTool,
  zeroCodeBundle,
} from "./canitrace-driver.mjs";

const AGENTS_INSTRUMENTATION = "@opentelemetry/instrumentation-openai-agents";
const OPENAI_INSTRUMENTATION = "@opentelemetry/instrumentation-openai";
let OpenAI;
let agents;

/** The SDKs, imported once the layer is set up, and a client as every call uses it. */
async function load() {
  OpenAI ??= (await import("openai")).default;
  agents ??= await import("@openai/agents");
  return { OpenAI, agents };
}

function client() {
  return new OpenAI({
    baseURL: process.env.OPENAI_BASE_URL,
    apiKey: process.env.OPENAI_API_KEY,
    maxRetries: 0,
    timeout: 30_000,
  });
}

/** L0: the application's SDK; the OpenAI Agents SDK as is. */
async function native() {
  const telemetry = pipeline();
  await load();
  return telemetry;
}

/** `version` (x.y.z) in `range`, a space-separated list of `>=`, `>`, `<=`, `<` or `=` x.y.z. */
function inRange(version, range) {
  const parse = (text) => {
    const match = /^(\d+)(?:\.(\d+))?(?:\.(\d+))?$/.exec(text);
    if (match === null) throw new SetupError(`not a plain version: ${JSON.stringify(text)}`);
    return match.slice(1).map((n) => Number(n ?? 0));
  };
  const compare = (a, b) => a.map((n, i) => n - b[i]).find((d) => d !== 0) ?? 0;
  const tests = { ">=": (d) => d >= 0, ">": (d) => d > 0, "<=": (d) => d <= 0, "<": (d) => d < 0 };
  return range.split(/\s+/).every((comparator) => {
    const [, operator, bound] = /^(>=|>|<=|<|=?)(.*)$/.exec(comparator);
    const difference = compare(parse(version), parse(bound));
    return (tests[operator] ?? ((d) => d === 0))(difference);
  });
}

/**
 * L3: L0 plus the two instrumentations. The agents instrumentation must be in place: the set-up
 * registered it, and it wraps the SDK's Runner. The OpenAI instrumentation is in place or declines the installed openai because it is
 * outside every version range its release supports; anything else (it supports this openai but
 * did not patch it) is a set-up error. Its supported versions are read from an instance created
 * disabled, so that it patches nothing.
 */
async function community() {
  const telemetry = pipeline();
  const { OpenAI, agents } = await load();
  if (process.env.OPENAI_AGENTS_DISABLE_TRACING) {
    throw new SetupError("the SDK's tracing is off: the agents instrumentation needs it on");
  }
  if (!agents.Runner.prototype.run.__wrapped) {
    throw new SetupError(`${AGENTS_INSTRUMENTATION} did not patch the Agents SDK`);
  }
  const { OpenAIInstrumentation } = await import(OPENAI_INSTRUMENTATION);
  const instrumentation = new OpenAIInstrumentation({ enabled: false });
  const { VERSION } = await import("openai/version");
  const supported = instrumentation.getModuleDefinitions().flatMap((d) => d.supportedVersions);
  const patched = Boolean(new OpenAI({ apiKey: "x" }).chat.completions.create.__wrapped);
  if (!patched) {
    if (supported.length === 0 || supported.some((range) => inRange(VERSION, range))) {
      throw new SetupError(
        `${OPENAI_INSTRUMENTATION} supports this SDK, ${VERSION}, but did not patch it`,
      );
    }
    console.error(
      `${OPENAI_INSTRUMENTATION} is installed and declines this openai: ` +
        `${VERSION} is outside ${JSON.stringify(supported)}`,
    );
  }
  return telemetry;
}

/** L3-auto: the SDK the zero-code bundle set up, whatever it instruments. */
async function zeroCode() {
  const telemetry = zeroCodeBundle();
  await load();
  // The SDK's own tracing exports to OpenAI by default; the layer's configuration is the bundle's
  // OTLP wiring only (ADR-0019), so the driver switches it off.
  agents.setTracingDisabled(true);
  return telemetry;
}

function newAgent(model, tools = [], name = "assistant") {
  const openai = client();
  agents.setDefaultOpenAIClient(openai);
  return new agents.Agent({
    name,
    instructions: "You are a helpful assistant.",
    model: new agents.OpenAIChatCompletionsModel(openai, model),
    tools,
  });
}

function cityTool(name, description) {
  return agents.tool({
    name,
    description,
    parameters: z.object({ city: z.string().describe("The city, for example Paris.") }),
    execute: (input) => runTool(name, input),
  });
}

async function chat(model) {
  const result = await agents.run(newAgent(model), PROMPT);
  const usage = result.state.usage;
  report({
    outcome: "completed",
    requests: usage.requests,
    input_tokens: usage.inputTokens,
    cached_tokens: usage.inputTokensDetails?.[0]?.cached_tokens ?? null,
    output_tokens: usage.outputTokens,
    output: Boolean(result.finalOutput),
  });
  return usage.requests === 1 ? 0 : 1;
}

async function chatRateLimited(model) {
  try {
    await agents.run(newAgent(model), PROMPT);
  } catch (error) {
    // The SDK may rethrow the client's error or wrap it; the status is the client's.
    const cause = error instanceof OpenAI.RateLimitError ? error : error?.cause;
    if (cause instanceof OpenAI.RateLimitError) {
      report({ outcome: "rate_limited", status: cause.status, code: cause.code });
      return 0;
    }
    throw error;
  }
  report({ outcome: "unexpected_success" });
  return 1;
}

async function runTools(model, tools, prompt, name) {
  const result = await agents.run(newAgent(model, tools, name), prompt);
  const called = result.newItems
    .filter((item) => item.type === "tool_call_item")
    .map((item) => item.rawItem.name);
  const requests = result.state.usage.requests;
  report({ outcome: "completed", requests, tools_called: called });
  const expected = tools.map((t) => t.name);
  return called.join() === expected.join() && requests === tools.length + 1 ? 0 : 1;
}

/** tool.call: one tool round trip: the model asks for get_weather, the SDK runs it, the model
 * answers. */
function toolCall(model) {
  return runTools(model, [cityTool("get_weather", WEATHER_DESCRIPTION)], TOOL_PROMPT, "assistant");
}

/** agent.loop: the agent weather_agent with both tools; `run` loops until the model answers. */
function agentLoop(model) {
  const tools = [
    cityTool("get_weather", WEATHER_DESCRIPTION),
    cityTool("get_time", TIME_DESCRIPTION),
  ];
  return runTools(model, tools, AGENT_PROMPT, AGENT_NAME);
}

const LAYERS = { L0: native, L3: community, "L3-auto": zeroCode };
const SCENARIOS = {
  "agent.loop": agentLoop,
  "chat.basic": chat,
  "chat.cached": chat,
  "chat.error": chatRateLimited,
  "tool.call": toolCall,
};

runDriver(LAYERS, SCENARIOS);
