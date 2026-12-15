import OpenAI from "openai";

export const PROMPT = "Summarise in one sentence why the nightly backup job finished late.";

export function createClient(config) {
  return new OpenAI({ maxRetries: config.maxRetries, timeout: config.timeoutMs });
}

/** One non-streamed chat completion; returns the reply text and the usage. */
export async function writeNote(client, config) {
  const completion = await client.chat.completions.create({
    model: config.model,
    messages: [{ role: "user", content: PROMPT }],
  });
  return {
    text: completion.choices[0]?.message?.content ?? "",
    model: completion.model,
    inputTokens: completion.usage?.prompt_tokens ?? 0,
    outputTokens: completion.usage?.completion_tokens ?? 0,
  };
}

export async function run(config, out, err, client = createClient(config)) {
  try {
    const result = await writeNote(client, config);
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
