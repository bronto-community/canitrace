import Anthropic from "@anthropic-ai/sdk";

export const PROMPT = "Draft a one-sentence status update announcing that the weekly planning notes are published.";

export function createClient(config) {
  return new Anthropic({ maxRetries: config.maxRetries, timeout: config.timeoutMs });
}

/** One non-streamed request; returns the reply text and the usage. */
export async function writeUpdate(client, config) {
  const message = await client.messages.create({
    model: config.model,
    max_tokens: config.maxTokens,
    messages: [{ role: "user", content: PROMPT }],
  });
  const text = message.content
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("");
  return {
    text,
    model: message.model,
    inputTokens: message.usage.input_tokens,
    outputTokens: message.usage.output_tokens,
  };
}

export async function run(config, out, err, client = createClient(config)) {
  try {
    const result = await writeUpdate(client, config);
    out.write(`${result.text}\n`);
    out.write(
      `model=${result.model} input_tokens=${result.inputTokens} output_tokens=${result.outputTokens}\n`,
    );
    return 0;
  } catch (error) {
    err.write(`error: ${error?.status ?? ""} ${error?.message ?? error}\n`.replace("error:  ", "error: "));
    return 1;
  }
}
