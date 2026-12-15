/**
 * Settings from the environment. The AWS SDK reads AWS_REGION, the credentials and
 * AWS_ENDPOINT_URL_BEDROCK_RUNTIME itself.
 */
function integer(value, fallback) {
  const parsed = Number.parseInt(value ?? "", 10);
  return Number.isNaN(parsed) ? fallback : parsed;
}

export function loadConfig(env = process.env) {
  return {
    modelId: env.BEDROCK_MODEL_ID || "us.amazon.nova-lite-v1:0",
    maxTokens: integer(env.BEDROCK_MAX_TOKENS, 64),
    maxAttempts: integer(env.BEDROCK_MAX_ATTEMPTS, 1),
    connectionTimeoutMs: integer(env.BEDROCK_CONNECTION_TIMEOUT_MS, 10_000),
    requestTimeoutMs: integer(env.BEDROCK_REQUEST_TIMEOUT_MS, 30_000),
  };
}
