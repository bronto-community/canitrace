package garden;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.chat.messages.AssistantMessage;
import org.springframework.ai.chat.metadata.ChatResponseMetadata;
import org.springframework.ai.chat.metadata.DefaultUsage;
import org.springframework.ai.chat.model.ChatModel;
import org.springframework.ai.chat.model.ChatResponse;
import org.springframework.ai.chat.model.Generation;
import org.springframework.ai.chat.prompt.Prompt;

class NameSuggesterTest {

    /** A chat model that answers from memory, and remembers what it was asked. */
    static class FakeChatModel implements ChatModel {
        final List<Prompt> prompts = new ArrayList<>();

        @Override
        public ChatResponse call(Prompt prompt) {
            prompts.add(prompt);
            return ChatResponse.builder()
                    .generations(List.of(new Generation(new AssistantMessage(" Seedling Post "))))
                    .metadata(ChatResponseMetadata.builder()
                            .model("test-model-1")
                            .usage(new DefaultUsage(12, 4))
                            .build())
                    .build();
        }
    }

    @Test
    void suggestAsksOnceAndTrimsTheReply() {
        FakeChatModel model = new FakeChatModel();
        Suggestion suggestion = new NameSuggester(ChatClient.builder(model)).suggest();
        assertEquals("Seedling Post", suggestion.text());
        assertEquals("test-model-1", suggestion.model());
        assertEquals(12, suggestion.inputTokens());
        assertEquals(4, suggestion.outputTokens());
        assertEquals(1, model.prompts.size());
        assertEquals(NameSuggester.PROMPT, model.prompts.get(0).getContents());
    }

    @Test
    void describeFallsBackToTheMessage() {
        assertEquals("the model call failed: boom", Cli.describe(new RuntimeException("boom")));
    }
}
