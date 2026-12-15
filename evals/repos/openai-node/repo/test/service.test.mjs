import assert from "node:assert/strict";
import { test } from "node:test";

import { loadConfig } from "../src/config.mjs";
import { PROMPT, run, writeNote } from "../src/service.mjs";

const reply = {
  model: "test-model",
  choices: [{ message: { content: "The backup waited on a slow disk." } }],
  usage: { prompt_tokens: 12, completion_tokens: 7 },
};

function fakeClient(behaviour) {
  const calls = [];
  return {
    calls,
    chat: {
      completions: {
        async create(params) {
          calls.push(params);
          return behaviour(params);
        },
      },
    },
  };
}

function sink() {
  let text = "";
  return { write: (chunk) => (text += chunk), get text() { return text; } };
}

test("config defaults and overrides", () => {
  assert.equal(loadConfig({}).model, "gpt-5-mini");
  assert.equal(loadConfig({ OPENAI_MODEL: "m", OPENAI_MAX_RETRIES: "2" }).maxRetries, 2);
});

test("writeNote sends the prompt once and returns text and usage", async () => {
  const client = fakeClient(() => reply);
  const result = await writeNote(client, loadConfig({ OPENAI_MODEL: "m" }));
  assert.equal(client.calls.length, 1);
  assert.equal(client.calls[0].messages[0].content, PROMPT);
  assert.equal(result.text, "The backup waited on a slow disk.");
  assert.equal(result.outputTokens, 7);
});

test("run prints the reply and a usage line", async () => {
  const out = sink();
  const code = await run(loadConfig({}), out, sink(), fakeClient(() => reply));
  assert.equal(code, 0);
  assert.equal(out.text.split("\n")[1], "model=test-model input_tokens=12 output_tokens=7");
});

test("run reports an API error on stderr and returns 1", async () => {
  const err = sink();
  const code = await run(loadConfig({}), sink(), err, fakeClient(() => { throw Object.assign(new Error("rate limited"), { status: 429 }); }));
  assert.equal(code, 1);
  assert.equal(err.text, "error: 429 rate limited\n");
});
