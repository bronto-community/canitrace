import { openai } from "@ai-sdk/openai";
import { generateText } from "ai";

export const PROMPT = "Write one sentence welcoming volunteers to Saturday's park clean-up.";

/** One non-streamed generation; `generate` is generateText unless a test passes its own. */
export async function writeNote(config, generate = generateText) {
  const result = await generate({
    model: openai.chat(config.model),
    prompt: PROMPT,
    maxRetries: config.maxRetries,
    abortSignal: AbortSignal.timeout(config.timeoutMs),
  });
  return {
    text: result.text,
    model: result.response.modelId,
    inputTokens: result.usage.inputTokens ?? 0,
    outputTokens: result.usage.outputTokens ?? 0,
  };
}

export async function run(config, out, err, generate = generateText) {
  try {
    const result = await writeNote(config, generate);
    out.write(`${result.text}\n`);
    out.write(
      `model=${result.model} input_tokens=${result.inputTokens} output_tokens=${result.outputTokens}\n`,
    );
    return 0;
  } catch (error) {
    err.write(`error: ${error?.statusCode ?? ""} ${error?.message ?? error}\n`.replace("error:  ", "error: "));
    return 1;
  }
}
