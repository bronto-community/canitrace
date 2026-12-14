/** Settings from the environment. The SDK reads OPENAI_API_KEY and OPENAI_BASE_URL itself. */
function integer(value, fallback) {
  const parsed = Number.parseInt(value ?? "", 10);
  return Number.isNaN(parsed) ? fallback : parsed;
}

export function loadConfig(env = process.env) {
  return {
    model: env.OPENAI_MODEL || "gpt-5-mini",
    maxRetries: integer(env.OPENAI_MAX_RETRIES, 0),
    timeoutMs: integer(env.OPENAI_TIMEOUT_MS, 30_000),
  };
}
