package digest;

import java.util.Map;

/**
 * Settings from the environment. The AWS SDK reads AWS_REGION, the credentials and
 * AWS_ENDPOINT_URL_BEDROCK_RUNTIME itself.
 */
public record Settings(String modelId, int maxTokens) {

    static final String DEFAULT_MODEL = "us.amazon.nova-lite-v1:0";
    static final int DEFAULT_MAX_TOKENS = 64;

    static Settings fromEnvironment() {
        return from(System.getenv());
    }

    static Settings from(Map<String, String> env) {
        String model = env.get("BEDROCK_MODEL_ID");
        int maxTokens = DEFAULT_MAX_TOKENS;
        try {
            maxTokens = Integer.parseInt(env.getOrDefault("BEDROCK_MAX_TOKENS", ""));
        } catch (NumberFormatException ignored) {
            // the default
        }
        return new Settings(model == null || model.isBlank() ? DEFAULT_MODEL : model, maxTokens);
    }
}
