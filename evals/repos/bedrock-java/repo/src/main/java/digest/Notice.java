package digest;

/** The sentence the model wrote and what the call cost in tokens. */
public record Notice(String text, String model, Integer inputTokens, Integer outputTokens) {}
