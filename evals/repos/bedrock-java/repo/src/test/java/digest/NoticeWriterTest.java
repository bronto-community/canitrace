package digest;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import software.amazon.awssdk.services.bedrockruntime.model.ContentBlock;
import software.amazon.awssdk.services.bedrockruntime.model.ConversationRole;
import software.amazon.awssdk.services.bedrockruntime.model.ConverseRequest;
import software.amazon.awssdk.services.bedrockruntime.model.ConverseResponse;
import software.amazon.awssdk.services.bedrockruntime.model.Message;
import software.amazon.awssdk.services.bedrockruntime.model.StopReason;

class NoticeWriterTest {

    static ConverseResponse answer(String text) {
        return ConverseResponse.builder()
                .output(o -> o.message(Message.builder()
                        .role(ConversationRole.ASSISTANT)
                        .content(ContentBlock.fromText(text))
                        .build()))
                .stopReason(StopReason.END_TURN)
                .usage(u -> u.inputTokens(12).outputTokens(4).totalTokens(16))
                .build();
    }

    @Test
    void writeAsksOnceAndTrimsTheReply() {
        List<ConverseRequest> asked = new ArrayList<>();
        NoticeWriter writer = new NoticeWriter(request -> {
            asked.add(request);
            return answer(" The lift is out of service on Monday morning. ");
        }, new Settings("test-model-1", 64));
        Notice notice = writer.write();
        assertEquals("The lift is out of service on Monday morning.", notice.text());
        assertEquals("test-model-1", notice.model());
        assertEquals(12, notice.inputTokens());
        assertEquals(4, notice.outputTokens());
        assertEquals(1, asked.size());
        assertEquals("test-model-1", asked.get(0).modelId());
        assertEquals(64, asked.get(0).inferenceConfig().maxTokens());
        assertEquals(NoticeWriter.PROMPT, asked.get(0).messages().get(0).content().get(0).text());
    }

    @Test
    void settingsHaveDefaults() {
        assertEquals(new Settings("us.amazon.nova-lite-v1:0", 64), Settings.from(Map.of()));
        assertEquals(
                new Settings("other", 32),
                Settings.from(Map.of("BEDROCK_MODEL_ID", "other", "BEDROCK_MAX_TOKENS", "32")));
    }

    @Test
    void describeFallsBackToTheMessage() {
        assertEquals("the model call failed: boom", Cli.describe(new RuntimeException("boom")));
    }
}
