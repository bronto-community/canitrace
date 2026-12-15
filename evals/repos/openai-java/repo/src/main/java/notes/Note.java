package notes;

/** The sentence the model wrote and what the call cost in tokens. */
public record Note(String text, String model, Long inputTokens, Long outputTokens) {}
