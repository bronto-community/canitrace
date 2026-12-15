package notes;

import java.util.Map;

/**
 * Settings from the environment. The client reads OPENAI_API_KEY and OPENAI_BASE_URL itself.
 */
public record Settings(String model) {

    static final String DEFAULT_MODEL = "gpt-5-mini";

    static Settings fromEnvironment() {
        return from(System.getenv());
    }

    static Settings from(Map<String, String> env) {
        String model = env.get("OPENAI_MODEL");
        return new Settings(model == null || model.isBlank() ? DEFAULT_MODEL : model);
    }
}
