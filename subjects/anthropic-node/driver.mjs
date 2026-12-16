// Driver for anthropic-node: runs one canitrace scenario against the mock (ADR-0013, ADR-0018,
// ADR-0026).
//
// One non-streamed `client.messages.create` per model call, with `maxRetries: 0` so a 429 stays one
// request, the same calls as anthropic-python's driver. The sandbox wiring comes from the
// environment: ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY (the mock, read by the SDK),
// OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL
// (what to do) and CANITRACE_LAYER (baked into the image). The pipeline check, the exit codes and
// the flush at exit are shared with the other Node.js drivers (./canitrace-driver.mjs, from
// subjects/_shared/node).
//
// Each layer's set-up is declared in subject.toml (ADR-0029): its start command preloads it before
// the driver runs, as an application loads its telemetry first (`node --import`). The driver only
// checks it took effect, and imports the SDK only then, so an instrumentation can hook the import.
//
// - L0 preloads the application's telemetry set-up (subjects/_shared/node/telemetry.mjs): the
//   OpenTelemetry SDK with OTLP export. The SDK's own tracing is on by default and uses the
//   global tracer provider, so the driver checks only that the client has it on.
// - L1 is L0 with the SDK's options at maximum, through the layer's configuration: message
//   content in its spans and debug logging. The driver checks both took effect on the client.
// - L3 is L0 plus the OpenTelemetry project's Anthropic instrumentation, registered with the SDK
//   as its README shows (L3/telemetry.mjs), and node started with OpenTelemetry's ESM loader
//   hook, which ES modules need (opentelemetry-js doc/esm-support.md). Its release patches only
//   @anthropic-ai/sdk below 0.134.0, so it declines this SDK; the driver goes ahead unpatched
//   only for that declared range (ADR-0023, ADR-0026). The SDK's own tracing stays at its
//   default, as nothing in the instrumentation's documentation turns it off.
// - L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), preloaded with
//   `node --import` and the same loader hook. The driver checks only the SDK: which
//   instrumentations the bundle brings is what is measured.

import {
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

const MAX_TOKENS = 64;
const INSTRUMENTATION = "@opentelemetry/instrumentation-anthropic";
let Anthropic;

/** The SDK, imported once the layer is set up, and a client as every call uses it. */
async function client() {
  Anthropic ??= (await import("@anthropic-ai/sdk")).default;
  return new Anthropic({ maxRetries: 0, timeout: 30_000 });
}

/** L0: the application's SDK; the Anthropic SDK's own tracing left at its default (on). */
async function native() {
  const telemetry = pipeline();
  if (!(await client()).openTelemetry.traces.enabled) {
    throw new SetupError("the SDK's tracing is turned off");
  }
  return telemetry;
}

/** L1: L0 with message content in the SDK's spans and its debug logging on. */
async function nativeMaximum() {
  const telemetry = await native();
  const anthropic = await client();
  if (anthropic.openTelemetry.traces.contentMode !== "content") {
    throw new SetupError("the SDK's tracing does not record content");
  }
  if (anthropic.logLevel !== "debug") {
    throw new SetupError("the SDK's debug logging is not on");
  }
  return telemetry;
}

/** `version` (x.y.z) in `range`, a space-separated list of `>=`, `>`, `<=`, `<` or `=` x.y.z. */
function inRange(version, range) {
  const parse = (text) => {
    const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(text);
    if (match === null) throw new SetupError(`not a plain version: ${JSON.stringify(text)}`);
    return match.slice(1).map(Number);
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
 * L3: L0 plus the instrumentation, in place, or declining the installed SDK because it is
 * outside every version range its release supports. Anything else (it supports this SDK but did
 * not patch it) is a set-up error. The set-up registered it; the driver reads its supported
 * versions from an instance of its own, created disabled so that it patches nothing.
 */
async function community() {
  const telemetry = pipeline();
  const anthropic = await client();
  if (anthropic.messages.create.__wrapped) {
    return telemetry;
  }
  const { AnthropicInstrumentation } = await import(INSTRUMENTATION);
  const instrumentation = new AnthropicInstrumentation({ enabled: false });
  const { VERSION } = await import("@anthropic-ai/sdk/version");
  const supported = instrumentation.getModuleDefinitions().flatMap((d) => d.supportedVersions);
  if (supported.length === 0 || supported.some((range) => inRange(VERSION, range))) {
    throw new SetupError(`${INSTRUMENTATION} supports this SDK, ${VERSION}, but did not patch it`);
  }
  console.error(
    `${INSTRUMENTATION} is installed and declines this @anthropic-ai/sdk: ` +
      `${VERSION} is outside ${JSON.stringify(supported)}`,
  );
  return telemetry;
}

/** L3-auto: the SDK the zero-code bundle set up, whatever it instruments. */
async function zeroCode() {
  const telemetry = zeroCodeBundle();
  await client();
  return telemetry;
}

async function create(model) {
  return (await client()).messages.create({
    model,
    max_tokens: MAX_TOKENS,
    messages: [{ role: "user", content: PROMPT }],
  });
}

async function chat(model) {
  const message = await create(model);
  report({
    outcome: "completed",
    id: message.id,
    model: message.model,
    stop_reason: message.stop_reason,
    input_tokens: message.usage.input_tokens,
    cache_read_input_tokens: message.usage.cache_read_input_tokens,
    output_tokens: message.usage.output_tokens,
  });
  return 0;
}

async function chatRateLimited(model) {
  try {
    await create(model);
  } catch (error) {
    if (error instanceof Anthropic.RateLimitError) {
      report({ outcome: "rate_limited", status: error.status, type: error.type });
      return 0;
    }
    throw error;
  }
  report({ outcome: "unexpected_success" });
  return 1;
}

/**
 * tool.call: one tool round trip, the application running the tool, as the SDK's tool use guide
 * shows it: the tools on every request, the reply's `tool_use` blocks answered with
 * `tool_result` blocks in the next user message.
 */
async function toolCall(model) {
  const anthropic = await client();
  const tools = [
    { name: "get_weather", description: WEATHER_DESCRIPTION, input_schema: CITY_SCHEMA },
  ];
  const messages = [{ role: "user", content: TOOL_PROMPT }];
  const request = () => anthropic.messages.create({ model, max_tokens: MAX_TOKENS, tools, messages });
  const first = await request();
  const results = first.content
    .filter((block) => block.type === "tool_use")
    .map((block) => ({
      type: "tool_result",
      tool_use_id: block.id,
      content: runTool(block.name, block.input),
    }));
  messages.push({ role: "assistant", content: first.content }, { role: "user", content: results });
  const second = await request();
  const stopReasons = [first.stop_reason, second.stop_reason];
  report({
    outcome: "completed",
    ids: [first.id, second.id],
    stop_reasons: stopReasons,
    tool_results: results.length,
  });
  return stopReasons.join() === "tool_use,end_turn" && results.length === 1 ? 0 : 1;
}

/**
 * agent.loop: the SDK's tool runner runs both tools until the model answers. It is the SDK's
 * documented way to let the SDK run tools and sits under `client.beta` (@anthropic-ai/sdk
 * 1.18.0, `beta.messages.toolRunner`, tools from `betaTool`; the docs page marks it beta). The
 * SDK has no agent, so no agent name is set anywhere.
 */
async function agentLoop(model) {
  const { betaTool } = await import("@anthropic-ai/sdk/helpers/beta/json-schema");
  const tool = (name, description) =>
    betaTool({
      name,
      description,
      inputSchema: CITY_SCHEMA,
      run: async (input) => runTool(name, input),
    });
  const runner = (await client()).beta.messages.toolRunner({
    model,
    max_tokens: MAX_TOKENS,
    tools: [tool("get_weather", WEATHER_DESCRIPTION), tool("get_time", TIME_DESCRIPTION)],
    messages: [{ role: "user", content: AGENT_PROMPT }],
  });
  const replies = [];
  for await (const message of runner) {
    replies.push(message);
  }
  const stopReasons = replies.map((message) => message.stop_reason);
  report({ outcome: "completed", ids: replies.map((m) => m.id), stop_reasons: stopReasons });
  return stopReasons.join() === "tool_use,tool_use,end_turn" ? 0 : 1;
}

const LAYERS = { L0: native, L1: nativeMaximum, L3: community, "L3-auto": zeroCode };
const SCENARIOS = {
  "agent.loop": agentLoop,
  "chat.basic": chat,
  "chat.cached": chat,
  "chat.error": chatRateLimited,
  "tool.call": toolCall,
};

run(LAYERS, SCENARIOS);
