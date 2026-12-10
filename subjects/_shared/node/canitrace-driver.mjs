// What every Node.js driver shares: the application's telemetry pipeline and its exit.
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
// stdout gets one JSON line of facts the mock served, never message content.

import { diag, DiagLogLevel, logs, metrics, trace } from "@opentelemetry/api";
import { OTLPLogExporter } from "@opentelemetry/exporter-logs-otlp-proto";
import { OTLPMetricExporter } from "@opentelemetry/exporter-metrics-otlp-proto";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { BatchLogRecordProcessor } from "@opentelemetry/sdk-logs";
import { PeriodicExportingMetricReader } from "@opentelemetry/sdk-metrics";
import { NodeSDK } from "@opentelemetry/sdk-node";

export const SERVICE_NAME = "canitrace-driver";
export const PROMPT = "Say hello.";
const FLUSH_MILLIS = 10_000;
const SUCCESS = 0; // ExportResultCode.SUCCESS of @opentelemetry/core
export const exportFailures = [];

/** The layer's telemetry is not set up as declared. */
export class SetupError extends Error {}

/** Records every export of `exporter` that does not succeed. */
function checked(exporter, signal) {
  const send = exporter.export.bind(exporter);
  exporter.export = (items, done) =>
    send(items, (result) => {
      if (result.code !== SUCCESS) {
        exportFailures.push(`${signal}: ${result.error ?? result.code}`);
      }
      done(result);
    });
  return exporter;
}

/**
 * The OpenTelemetry SDK for Node.js with OTLP/HTTP (protobuf) export of traces, metrics and
 * logs, registered globally, as an application starts it. Its endpoint is
 * OTEL_EXPORTER_OTLP_ENDPOINT, from the sandbox wiring. `instrumentations` are the layer's, if
 * any.
 */
export function setupSdk(instrumentations = []) {
  const sdk = new NodeSDK({
    serviceName: SERVICE_NAME,
    traceExporter: checked(new OTLPTraceExporter(), "traces"),
    metricReaders: [
      new PeriodicExportingMetricReader({ exporter: checked(new OTLPMetricExporter(), "metrics") }),
    ],
    logRecordProcessors: [
      new BatchLogRecordProcessor({ exporter: checked(new OTLPLogExporter(), "logs") }),
    ],
    instrumentations,
  });
  sdk.start();
  return installedSdk();
}

function delegate(provider) {
  return typeof provider?.getDelegate === "function" ? provider.getDelegate() : provider;
}

function isSdk(provider) {
  return typeof provider?.forceFlush === "function" && typeof provider?.shutdown === "function";
}

/**
 * The global providers someone set up (the driver's SDK, or the zero-code bundle), checked to
 * be the SDK's: providers that can be flushed. Call `watchErrors` to see failed exports of
 * exporters the driver did not build.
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

/**
 * L3-auto: the SDK the zero-code bundle set up, whatever the bundle instruments.
 *
 * The bundle's choice of instrumentations is what L3-auto measures (ADR-0019), so the driver
 * requires none of them; it checks only that the bundle installed SDK providers.
 */
export function zeroCodeBundle() {
  watchErrors();
  return installedSdk();
}

/**
 * Count errors the OpenTelemetry API's diagnostic logger reports, such as a failed export, as
 * failed exports: for pipelines whose exporters the driver did not build. Warnings and below go
 * nowhere, as without a logger.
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
