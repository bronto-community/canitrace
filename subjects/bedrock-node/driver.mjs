// Driver for bedrock-node: runs one canitrace scenario against the mock (ADR-0013, ADR-0022,
// ADR-0026).
//
// One non-streamed `ConverseCommand` per model call on a `BedrockRuntimeClient` from the AWS SDK
// for JavaScript v3, with retries off (`maxAttempts: 1`) so a 429 stays one request, the same
// call as bedrock-python's driver.
//
// The client is given the SDK's HTTP/1.1 request handler (`NodeHttpHandler` from
// @smithy/node-http-handler, as the SDK's documentation configures one). Bedrock Runtime's client
// defaults to its HTTP/2 handler (`NodeHttp2Handler`, in the client's runtime configuration),
// which on the real API's https endpoint negotiates HTTP/2 with TLS, and on the mock's plain
// http endpoint opens HTTP/2 without TLS, which the mock, an HTTP/1.1 server, cannot answer
// (ADR-0026's 2026-12-10 amendment). Everything above HTTP, and so every instrumentation of the
// SDK, is the same with either handler.
//
// The sandbox wiring comes from the environment, read by the SDK itself:
// AWS_ENDPOINT_URL_BEDROCK_RUNTIME (the mock), dummy AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY
// (the SDK signs with them, the mock checks no signature) and AWS_REGION (the variable the
// JavaScript SDK reads; boto3 reads AWS_DEFAULT_REGION); OTEL_EXPORTER_OTLP_ENDPOINT (the
// collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER
// (baked into the image). The pipeline check, the exit codes and the flush at exit are shared with
// the other Node.js drivers (./canitrace-driver.mjs, from subjects/_shared/node).
//
// Each layer's set-up is declared in subject.toml (ADR-0029): its start command preloads it before
// the driver runs, as an application loads its telemetry first (`node --import`). The driver only
// checks it took effect, and imports the SDK only then, so an instrumentation can hook the import.
//
// - L0 preloads the application's telemetry set-up (subjects/_shared/node/telemetry.mjs): the
//   OpenTelemetry SDK with OTLP export. The AWS SDK emits nothing through it; L0 measures that.
// - L3 is L0 plus the OpenTelemetry project's AWS SDK instrumentation, registered with NodeSDK as
//   its README shows, with its default options (L3/telemetry.mjs), and node started with
//   OpenTelemetry's ESM loader hook, which ES modules need (opentelemetry-js
//   doc/esm-support.md). The driver checks that the instrumentation has wrapped the client's
//   `send`.
// - L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), preloaded with
//   `node --import` and the same loader hook. The driver checks only the SDK: which
//   instrumentations the bundle brings is what is measured.

import {
  CITY_SCHEMA,
  PROMPT,
  SetupError,
  TOOL_PROMPT,
  WEATHER_DESCRIPTION,
  pipeline,
  report,
  run,
  runTool,
  zeroCodeBundle,
} from "./canitrace-driver.mjs";

const MAX_TOKENS = 64;
const INSTRUMENTATION = "@opentelemetry/instrumentation-aws-sdk";
let Bedrock;
let NodeHttpHandler;

/** The SDK, imported once the layer is set up, and a client as every call uses it. */
async function client() {
  Bedrock ??= await import("@aws-sdk/client-bedrock-runtime");
  NodeHttpHandler ??= (await import("@smithy/node-http-handler")).NodeHttpHandler;
  return new Bedrock.BedrockRuntimeClient({
    maxAttempts: 1,
    requestHandler: new NodeHttpHandler({ connectionTimeout: 10_000, requestTimeout: 30_000 }),
  });
}

/** L0: the application's SDK; the AWS SDK has no telemetry setting to leave at its default. */
async function native() {
  const telemetry = pipeline();
  await client();
  return telemetry;
}

/**
 * L3: L0 plus the instrumentation, registered by the set-up as its README shows, checked to be
 * in place: the instrumentation wraps `send` of the Smithy client every AWS SDK client extends.
 */
async function community() {
  const telemetry = pipeline();
  const bedrock = await client();
  if (!bedrock.send.__wrapped) {
    throw new SetupError(`${INSTRUMENTATION} did not patch the AWS SDK client`);
  }
  return telemetry;
}

/** L3-auto: the SDK the zero-code bundle set up, whatever it instruments. */
async function zeroCode() {
  const telemetry = zeroCodeBundle();
  await client();
  return telemetry;
}

async function converse(model) {
  return (await client()).send(
    new Bedrock.ConverseCommand({
      modelId: model,
      messages: [{ role: "user", content: [{ text: PROMPT }] }],
      inferenceConfig: { maxTokens: MAX_TOKENS },
    }),
  );
}

async function chat(model) {
  const response = await converse(model);
  report({
    outcome: "completed",
    stop_reason: response.stopReason,
    input_tokens: response.usage.inputTokens,
    cache_read_input_tokens: response.usage.cacheReadInputTokens ?? null,
    output_tokens: response.usage.outputTokens,
    attempts: response.$metadata.attempts,
  });
  return 0;
}

async function chatThrottled(model) {
  try {
    await converse(model);
  } catch (error) {
    if (error instanceof Bedrock.BedrockRuntimeServiceException) {
      const status = error.$metadata.httpStatusCode;
      report({ outcome: "throttled", status, code: error.name });
      return status === 429 && error instanceof Bedrock.ThrottlingException ? 0 : 1;
    }
    throw error;
  }
  report({ outcome: "unexpected_success" });
  return 1;
}

/**
 * tool.call: one tool round trip, the application running the tool, as the Converse API's tool
 * use guide shows it: the tool configuration on every request, the model's message appended,
 * then a user message with one `toolResult` per `toolUse`.
 */
async function toolCall(model) {
  const bedrock = await client();
  const toolConfig = {
    tools: [
      {
        toolSpec: {
          name: "get_weather",
          description: WEATHER_DESCRIPTION,
          inputSchema: { json: CITY_SCHEMA },
        },
      },
    ],
  };
  const messages = [{ role: "user", content: [{ text: TOOL_PROMPT }] }];
  const converse = () =>
    bedrock.send(
      new Bedrock.ConverseCommand({
        modelId: model,
        messages,
        toolConfig,
        inferenceConfig: { maxTokens: MAX_TOKENS },
      }),
    );
  const first = await converse();
  const reply = first.output.message;
  const results = reply.content
    .filter((block) => block.toolUse !== undefined)
    .map(({ toolUse }) => ({
      toolResult: {
        toolUseId: toolUse.toolUseId,
        content: [{ text: runTool(toolUse.name, toolUse.input) }],
        status: "success",
      },
    }));
  messages.push(reply, { role: "user", content: results });
  const second = await converse();
  const stopReasons = [first.stopReason, second.stopReason];
  report({ outcome: "completed", stop_reasons: stopReasons, tool_results: results.length });
  return stopReasons.join() === "tool_use,end_turn" && results.length === 1 ? 0 : 1;
}

const LAYERS = { L0: native, L3: community, "L3-auto": zeroCode };
const SCENARIOS = {
  "chat.basic": chat,
  "chat.cached": chat,
  "chat.error": chatThrottled,
  "tool.call": toolCall,
};

run(LAYERS, SCENARIOS);
