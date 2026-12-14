import { BedrockRuntimeClient, ConverseCommand } from "@aws-sdk/client-bedrock-runtime";
import { NodeHttpHandler } from "@smithy/node-http-handler";

export const PROMPT = "Write one sentence announcing that the conference room booking calendar has moved.";

export function createClient(config) {
  return new BedrockRuntimeClient({
    maxAttempts: config.maxAttempts,
    requestHandler: new NodeHttpHandler({
      connectionTimeout: config.connectionTimeoutMs,
      requestTimeout: config.requestTimeoutMs,
    }),
  });
}

/** One Converse call; returns the reply text and the usage. */
export async function writeAnnouncement(client, config) {
  const response = await client.send(
    new ConverseCommand({
      modelId: config.modelId,
      messages: [{ role: "user", content: [{ text: PROMPT }] }],
      inferenceConfig: { maxTokens: config.maxTokens },
    }),
  );
  const text = (response.output?.message?.content ?? []).map((block) => block.text ?? "").join("");
  return {
    text,
    inputTokens: response.usage?.inputTokens ?? 0,
    outputTokens: response.usage?.outputTokens ?? 0,
  };
}

export async function run(config, out, err, client = createClient(config)) {
  try {
    const result = await writeAnnouncement(client, config);
    out.write(`${result.text}\n`);
    out.write(
      `model=${config.modelId} input_tokens=${result.inputTokens} output_tokens=${result.outputTokens}\n`,
    );
    return 0;
  } catch (error) {
    const status = error?.$metadata?.httpStatusCode ?? "";
    err.write(`error: ${error?.name ?? "Error"} ${status} ${error?.message ?? error}\n`);
    return 1;
  }
}
