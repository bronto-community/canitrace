// OpenTelemetry for this application, with the OpenTelemetry project's OpenAI Agents and OpenAI
// instrumentations: traces, metrics and logs, exported over OTLP/HTTP.
//
// Load it before your application, with OpenTelemetry's loader hook, which ES modules need:
// node --experimental-loader=@opentelemetry/instrumentation/hook.mjs --import ./telemetry.mjs
// <your entry point>. The exporters read where to send from OTEL_EXPORTER_OTLP_ENDPOINT, and the
// service name comes from OTEL_SERVICE_NAME.

import { OTLPLogExporter } from "@opentelemetry/exporter-logs-otlp-proto";
import { OTLPMetricExporter } from "@opentelemetry/exporter-metrics-otlp-proto";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { OpenAIInstrumentation } from "@opentelemetry/instrumentation-openai";
import { OpenAIAgentsInstrumentation } from "@opentelemetry/instrumentation-openai-agents";
import { BatchLogRecordProcessor } from "@opentelemetry/sdk-logs";
import { PeriodicExportingMetricReader } from "@opentelemetry/sdk-metrics";
import { NodeSDK } from "@opentelemetry/sdk-node";

const sdk = new NodeSDK({
  traceExporter: new OTLPTraceExporter(),
  metricReaders: [new PeriodicExportingMetricReader({ exporter: new OTLPMetricExporter() })],
  logRecordProcessors: [new BatchLogRecordProcessor({ exporter: new OTLPLogExporter() })],
  instrumentations: [
    // Replace the SDK's trace exporter to OpenAI with this one's, so nothing leaves the process
    // but OTLP; tool arguments and results are not captured (the default, made explicit).
    new OpenAIAgentsInstrumentation({ disableOpenAITraceExport: true, captureMessageContent: false }),
    new OpenAIInstrumentation(),
  ],
});
sdk.start();

// A short-lived program would end before the exporters' timers fire and lose what it recorded:
// export it when the event loop empties, or on SIGTERM or SIGINT, waiting at most 5 seconds.
let stopping;
function shutdown() {
  stopping ??= new Promise((resolve) => {
    const timer = setTimeout(resolve, 5000);
    sdk
      .shutdown()
      .catch(() => {})
      .finally(() => {
        clearTimeout(timer);
        resolve();
      });
  });
  return stopping;
}
process.once("beforeExit", shutdown);
for (const [signal, code] of [["SIGTERM", 143], ["SIGINT", 130]]) {
  process.once(signal, () => shutdown().then(() => process.exit(code)));
}
