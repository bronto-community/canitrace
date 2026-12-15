package garden;

/** A suggested name and what the model call cost in tokens. */
public record Suggestion(String text, String model, Integer inputTokens, Integer outputTokens) {}
