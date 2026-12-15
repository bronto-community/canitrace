package garden;

import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.chat.metadata.Usage;
import org.springframework.ai.chat.model.ChatResponse;
import org.springframework.stereotype.Service;

/** The one model call this application makes. */
@Service
public class NameSuggester {

    static final String PROMPT = "Suggest a short, friendly name for the newsletter of a community garden.";

    private final ChatClient client;

    public NameSuggester(ChatClient.Builder builder) {
        this.client = builder.build();
    }

    public Suggestion suggest() {
        ChatResponse response = client.prompt().user(PROMPT).call().chatResponse();
        if (response == null || response.getResult() == null) {
            throw new IllegalStateException("the model returned no answer");
        }
        Usage usage = response.getMetadata().getUsage();
        String text = response.getResult().getOutput().getText();
        return new Suggestion(
                text == null ? "" : text.strip(),
                response.getMetadata().getModel(),
                usage == null ? null : usage.getPromptTokens(),
                usage == null ? null : usage.getCompletionTokens());
    }
}
