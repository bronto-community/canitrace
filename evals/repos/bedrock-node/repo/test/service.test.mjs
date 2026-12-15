import assert from "node:assert/strict";
import { test } from "node:test";

import { loadConfig } from "../src/config.mjs";
import { PROMPT, run, writeAnnouncement } from "../src/service.mjs";

const reply = {
  output: { message: { role: "assistant", content: [{ text: "The booking calendar has moved." }] } },
  usage: { inputTokens: 12, outputTokens: 7 },
};

function fakeClient(behaviour) {
  const calls = [];
  return {
    calls,
    async send(command) {
      calls.push(command.input);
      return behaviour(command.input);
    },
  };
}

function sink() {
  let text = "";
  return { write: (chunk) => (text += chunk), get text() { return text; } };
}

test("config defaults and overrides", () => {
  assert.equal(loadConfig({}).maxAttempts, 1);
  assert.equal(loadConfig({ BEDROCK_MODEL_ID: "m" }).modelId, "m");
});

test("writeAnnouncement sends the prompt once and returns text and usage", async () => {
  const client = fakeClient(() => reply);
  const result = await writeAnnouncement(client, loadConfig({ BEDROCK_MODEL_ID: "m" }));
  assert.equal(client.calls.length, 1);
  assert.equal(client.calls[0].modelId, "m");
  assert.equal(client.calls[0].messages[0].content[0].text, PROMPT);
  assert.equal(result.text, "The booking calendar has moved.");
  assert.equal(result.inputTokens, 12);
});

test("run prints the reply and a usage line", async () => {
  const out = sink();
  const config = loadConfig({ BEDROCK_MODEL_ID: "m" });
  const code = await run(config, out, sink(), fakeClient(() => reply));
  assert.equal(code, 0);
  assert.equal(out.text.split("\n")[1], "model=m input_tokens=12 output_tokens=7");
});

test("run reports a throttling error on stderr and returns 1", async () => {
  const err = sink();
  const throttled = () => {
    throw Object.assign(new Error("Too many requests"), {
      name: "ThrottlingException",
      $metadata: { httpStatusCode: 429 },
    });
  };
  const code = await run(loadConfig({}), sink(), err, fakeClient(throttled));
  assert.equal(code, 1);
  assert.equal(err.text, "error: ThrottlingException 429 Too many requests\n");
});
