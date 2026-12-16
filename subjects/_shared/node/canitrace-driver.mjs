// What every Node.js driver shares: checking the layer's pipeline, and the exit.
//
// The Node.js counterpart of subjects/_shared/python/canitrace_driver.py (ADR-0013, ADR-0026),
// plain ES modules without a build step. It is copied next to each Node.js subject's driver
// (see the subject's Dockerfile), which imports it as ./canitrace-driver.mjs. A driver declares
// its layers and scenarios and hands them to `run`, which runs one scenario and exits as
// ADR-0013 describes:
//
// - 0 when the scenario went as scripted, 1 for any other outcome of the scenario,
// - 2 for an unknown scenario or layer,
// - 3 when the layer's telemetry is not set up as declared, or could not be exported or flushed.
//
// The driver sets up no telemetry itself (ADR-0029). The layer's declared start command does,
// before the driver runs: it preloads the layer's bootstrap file (`--import ./telemetry.mjs`) or
// the zero-code bundle. A layer's check then finds the pipeline that set-up installed
// (`installedSdk`) and counts the errors its exporters report as failed exports (`watchErrors`).
//
// stdout gets one JSON line of facts the mock served, never message content.

import { diag, DiagLogLevel, logs, metrics, trace } from "@opentelemetry/api";

export const PROMPT = "Say hello.";
/** tool.call: the question that makes the model ask for get_weather once (ADR-0033). */
export const TOOL_PROMPT = "What is the weather in Paris?";
/** agent.loop: the question for weather_agent, which asks for get_weather, then get_time. */
export const AGENT_PROMPT = "What is the weather and the local time in Paris?";
export const AGENT_NAME = "weather_agent";
/** The JSON schema of both tools' input, for SDKs that declare tools as JSON schema. */
export const CITY_SCHEMA = {
  type: "object",
  properties: { city: { type: "string", description: "The city, for example Paris." } },
  required: ["city"],
};
export const WEATHER_DESCRIPTION = "Get the current weather in a city.";
export const TIME_DESCRIPTION = "Get the current local time in a city.";

/** The scenarios' tools: fixed, local functions with no I/O (ADR-0033). */
export const TOOLS = {
  get_weather: ({ city }) => `Sunny, 21 degrees Celsius in ${city}.`,
  get_time: ({ city }) => `It is 14:00 in ${city}.`,
};

/** Run the tool the model asked for, as an application does. */
export function runTool(name, input) {
  return TOOLS[name](input);
}

const FLUSH_MILLIS = 10_000;
export const exportFailures = [];

/** The layer's telemetry is not set up as declared. */
export class SetupError extends Error {}

function delegate(provider) {
  return typeof provider?.getDelegate === "function" ? provider.getDelegate() : provider;
}

function isSdk(provider) {
  return typeof provider?.forceFlush === "function" && typeof provider?.shutdown === "function";
}

/**
 * The global providers the layer's set-up installed (its bootstrap file, or the zero-code
 * bundle), checked to be the SDK's: providers that can be flushed. Call `watchErrors` to see
 * failed exports: the driver builds no exporter.
 */
export function installedSdk() {
  const providers = [
    delegate(trace.getTracerProvider()),
    delegate(metrics.getMeterProvider()),
    delegate(logs.getLoggerProvider()),
  ];
  const missing = ["tracer", "meter", "logger"].filter((_, i) => !isSdk(providers[i]));
  if (missing.length > 0) {
    const which = missing.join(", ");
    throw new SetupError(`the OpenTelemetry SDK is not installed: no ${which} provider`);
  }
  return { providers };
}

/** The SDK the layer's set-up installed, with failed exports watched. */
export function pipeline() {
  watchErrors();
  return installedSdk();
}

/**
 * L3-auto: the SDK the zero-code bundle set up, whatever the bundle instruments.
 *
 * The bundle's choice of instrumentations is what L3-auto measures (ADR-0019), so the driver
 * requires none of them; it checks only that the bundle installed SDK providers.
 */
export function zeroCodeBundle() {
  return pipeline();
}

/**
 * Count errors the OpenTelemetry API's diagnostic logger reports, such as a failed export, as
 * failed exports, as the driver builds no exporter. Warnings and below go nowhere, as without a
 * logger.
 */
export function watchErrors() {
  const record = (...args) => exportFailures.push(args.map(String).join(" "));
  const ignore = () => {};
  diag.setLogger(
    { error: record, warn: ignore, info: ignore, debug: ignore, verbose: ignore },
    { logLevel: DiagLogLevel.ERROR, suppressOverrideMessage: true },
  );
}

export function report(facts) {
  const sorted = Object.fromEntries(Object.entries(facts).sort(([a], [b]) => (a < b ? -1 : 1)));
  process.stdout.write(`${JSON.stringify(sorted)}\n`);
}

function timeout(promise, millis) {
  let timer;
  const expired = new Promise((resolve) => {
    timer = setTimeout(() => resolve(false), millis);
  });
  return Promise.race([promise.then(() => true), expired]).finally(() => clearTimeout(timer));
}

/** Flush and shut down every provider; false if anything was not exported. */
async function shutdown(telemetry) {
  let flushed = true;
  for (const provider of telemetry.providers) {
    try {
      flushed = (await timeout(provider.forceFlush(), FLUSH_MILLIS)) && flushed;
    } catch (error) {
      exportFailures.push(`flush: ${error}`);
    }
  }
  for (const provider of telemetry.providers) {
    try {
      await timeout(provider.shutdown(), FLUSH_MILLIS);
    } catch (error) {
      exportFailures.push(`shutdown: ${error}`);
    }
  }
  return flushed && exportFailures.length === 0;
}

/** Set up the baked-in layer, run the scenario the runner asked for, flush. The exit code. */
export async function main(layers, scenarios) {
  const layer = process.env.CANITRACE_LAYER ?? "";
  const scenario = process.env.CANITRACE_SCENARIO ?? "";
  if (!Object.hasOwn(layers, layer) || !Object.hasOwn(scenarios, scenario)) {
    console.error(`unknown layer ${JSON.stringify(layer)} or scenario ${JSON.stringify(scenario)}`);
    return 2;
  }
  let telemetry;
  try {
    telemetry = await layers[layer]();
  } catch (error) {
    if (error instanceof SetupError) {
      console.error(error.message);
      return 3;
    }
    throw error;
  }
  let code;
  try {
    code = await scenarios[scenario](process.env.CANITRACE_REQUEST_MODEL);
  } finally {
    if (!(await shutdown(telemetry))) {
      console.error(`telemetry not exported: ${JSON.stringify(exportFailures)}`);
      code = 3;
    }
  }
  return code;
}

/** `main`, then exit with its code; anything it throws is printed and exits 1. */
export function run(layers, scenarios) {
  main(layers, scenarios).then(
    (code) => process.exit(code),
    (error) => {
      console.error(error);
      process.exit(1);
    },
  );
}
