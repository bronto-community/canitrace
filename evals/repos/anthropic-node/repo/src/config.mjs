/** Settings from the environment. The SDK reads ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL itself. */
function integer(value, fallback) {
  const parsed = Number.parseInt(value ?? "", 10);
  return Number.isNaN(parsed) ? fallback : parsed;
}

export function loadConfig(env = process.env) {
  return {
    model: env.ANTHROPIC_MODEL || "claude-haiku-4-5",
    maxTokens: integer(env.ANTHROPIC_MAX_TOKENS, 64),
    maxRetries: integer(env.ANTHROPIC_MAX_RETRIES, 0),
    timeoutMs: integer(env.ANTHROPIC_TIMEOUT_MS, 30_000),
  };
}
