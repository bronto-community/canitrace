// Driver for openai-node: runs one canitrace scenario against the mock (ADR-0011, ADR-0013,
// ADR-0026).
//
// One non-streamed `client.chat.completions.create` per scenario, with `maxRetries: 0` so a 429
// stays one request, the same calls as openai-python's driver. The sandbox wiring comes from the
// environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock, read by the SDK),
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
//   OpenTelemetry SDK with OTLP export. The SDK has no OpenTelemetry code of its own, so
//   anything it emitted would be captured, and nothing is expected.
// - L1 is L0 with the SDK's one telemetry option at maximum, through the layer's configuration:
//   debug logging (OPENAI_LOG=debug) to the console. The driver checks it took effect on the
//   client.
// - L3 is L0 plus the OpenTelemetry project's OpenAI instrumentation, registered with the SDK
//   as its README shows (L3/telemetry.mjs), and node started with OpenTelemetry's ESM loader
//   hook, which ES modules need (opentelemetry-js doc/esm-support.md). Its release patches only
//   openai >=4.19.0 <7, so it declines this SDK; the driver goes ahead unpatched only for that
//   declared range (ADR-0023, ADR-0026).
// - L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), preloaded with
//   `node --import` and the same loader hook. The driver checks only the SDK:
//   which instrumentations the bundle brings is what is measured.

import {
  PROMPT,
  SetupError,
  pipeline,
  report,
  run,
  zeroCodeBundle,
} from "./canitrace-driver.mjs";

const INSTRUMENTATION = "@opentelemetry/instrumentation-openai";
let OpenAI;

/** The SDK, imported once the layer is set up, and a client as every call uses it. */
async function client() {
  OpenAI ??= (await import("openai")).default;
  return new OpenAI({ maxRetries: 0, timeout: 30_000 });
}

/** L0: the application's SDK; the OpenAI SDK as is. */
async function native() {
  const telemetry = pipeline();
  await client();
  return telemetry;
}

/** L1: L0 with the SDK's debug logging on. */
async function nativeMaximum() {
  const telemetry = pipeline();
  if ((await client()).logLevel !== "debug") {
    throw new SetupError("the SDK's debug logging is not on");
  }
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
 * L3: L0 plus the instrumentation, in place, or declining the installed SDK because it is
 * outside every version range its release supports. Anything else (it supports this SDK but did
 * not patch it) is a set-up error. The set-up registered it; the driver reads its supported
 * versions from an instance of its own, created disabled so that it patches nothing.
 */
async function community() {
  const telemetry = pipeline();
  const openai = await client();
  if (openai.chat.completions.create.__wrapped) {
    return telemetry;
  }
  const { OpenAIInstrumentation } = await import(INSTRUMENTATION);
  const instrumentation = new OpenAIInstrumentation({ enabled: false });
  const { VERSION } = await import("openai/version");
  const supported = instrumentation.getModuleDefinitions().flatMap((d) => d.supportedVersions);
  if (supported.length === 0 || supported.some((range) => inRange(VERSION, range))) {
    throw new SetupError(`${INSTRUMENTATION} supports this SDK, ${VERSION}, but did not patch it`);
  }
  console.error(
    `${INSTRUMENTATION} is installed and declines this openai: ` +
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
  return (await client()).chat.completions.create({
    model,
    messages: [{ role: "user", content: PROMPT }],
  });
}

async function chat(model) {
  const completion = await create(model);
  const usage = completion.usage;
  report({
    outcome: "completed",
    id: completion.id,
    model: completion.model,
    finish_reasons: completion.choices.map((c) => c.finish_reason),
    prompt_tokens: usage?.prompt_tokens ?? null,
    cached_tokens: usage?.prompt_tokens_details?.cached_tokens ?? null,
    completion_tokens: usage?.completion_tokens ?? null,
  });
  return 0;
}

async function chatRateLimited(model) {
  try {
    await create(model);
  } catch (error) {
    if (error instanceof OpenAI.RateLimitError) {
      report({ outcome: "rate_limited", status: error.status, code: error.code });
      return 0;
    }
    throw error;
  }
  report({ outcome: "unexpected_success" });
  return 1;
}

const LAYERS = { L0: native, L1: nativeMaximum, L3: community, "L3-auto": zeroCode };
const SCENARIOS = { "chat.basic": chat, "chat.cached": chat, "chat.error": chatRateLimited };

run(LAYERS, SCENARIOS);
