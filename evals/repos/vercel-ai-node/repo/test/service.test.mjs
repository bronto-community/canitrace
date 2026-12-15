import assert from "node:assert/strict";
import { test } from "node:test";

import { loadConfig } from "../src/config.mjs";
import { PROMPT, run, writeNote } from "../src/service.mjs";

const reply = {
  text: "Welcome, volunteers!",
  response: { modelId: "test-model" },
  usage: { inputTokens: 12, outputTokens: 7 },
};

function fakeGenerate(behaviour) {
  const calls = [];
  const generate = async (params) => {
    calls.push(params);
    return behaviour(params);
  };
  generate.calls = calls;
  return generate;
}

function sink() {
  let text = "";
  return { write: (chunk) => (text += chunk), get text() { return text; } };
}

test("config defaults and overrides", () => {
  assert.equal(loadConfig({}).model, "gpt-5-mini");
  assert.equal(loadConfig({ OPENAI_MODEL: "m", OPENAI_MAX_RETRIES: "2" }).maxRetries, 2);
});

test("writeNote generates once with the prompt and no retries", async () => {
  const generate = fakeGenerate(() => reply);
  const result = await writeNote(loadConfig({ OPENAI_MODEL: "m" }), generate);
  assert.equal(generate.calls.length, 1);
  assert.equal(generate.calls[0].prompt, PROMPT);
  assert.equal(generate.calls[0].maxRetries, 0);
  assert.equal(result.text, "Welcome, volunteers!");
  assert.equal(result.inputTokens, 12);
});

test("run prints the reply and a usage line", async () => {
  const out = sink();
  const code = await run(loadConfig({}), out, sink(), fakeGenerate(() => reply));
  assert.equal(code, 0);
  assert.equal(out.text.split("\n")[1], "model=test-model input_tokens=12 output_tokens=7");
});

test("run reports an API error on stderr and returns 1", async () => {
  const err = sink();
  const failing = fakeGenerate(() => { throw Object.assign(new Error("rate limited"), { statusCode: 429 }); });
  const code = await run(loadConfig({}), sink(), err, failing);
  assert.equal(code, 1);
  assert.equal(err.text, "error: 429 rate limited\n");
});
