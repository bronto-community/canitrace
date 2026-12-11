// OpenTelemetry for this application, and the AI SDK's OpenTelemetry integration: traces,
// metrics and logs, exported over OTLP/HTTP.
//
// Load it before your application: node --import ./telemetry.mjs <your entry point>. The exporters
// read where to send from OTEL_EXPORTER_OTLP_ENDPOINT, and the service name comes from
// OTEL_SERVICE_NAME.

import { OpenTelemetry } from "@ai-sdk/otel";
import { OTLPLogExporter } from "@opentelemetry/exporter-logs-otlp-proto";
import { OTLPMetricExporter } from "@opentelemetry/exporter-metrics-otlp-proto";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { BatchLogRecordProcessor } from "@opentelemetry/sdk-logs";
import { PeriodicExportingMetricReader } from "@opentelemetry/sdk-metrics";
import { NodeSDK } from "@opentelemetry/sdk-node";
import { registerTelemetry } from "ai";

const sdk = new NodeSDK({
  traceExporter: new OTLPTraceExporter(),
  metricReaders: [new PeriodicExportingMetricReader({ exporter: new OTLPMetricExporter() })],
  logRecordProcessors: [new BatchLogRecordProcessor({ exporter: new OTLPLogExporter() })],
});
sdk.start();

registerTelemetry(new OpenTelemetry());
