package notes;

import static org.junit.jupiter.api.Assertions.assertEquals;

import com.openai.models.chat.completions.ChatCompletion;
import com.openai.models.chat.completions.ChatCompletionCreateParams;
import com.openai.models.chat.completions.ChatCompletionMessage;
import com.openai.models.completions.CompletionUsage;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

class NoteWriterTest {

    static ChatCompletion answer(String text) {
        return ChatCompletion.builder()
                .id("chatcmpl-test")
                .created(0)
                .model("test-model-1")
                .addChoice(ChatCompletion.Choice.builder()
                        .index(0)
                        .finishReason(ChatCompletion.Choice.FinishReason.STOP)
                        .message(ChatCompletionMessage.builder()
                                .content(text)
                                .build())
                        .build())
                .usage(CompletionUsage.builder()
                        .promptTokens(12)
                        .completionTokens(4)
                        .totalTokens(16)
                        .build())
                .build();
    }

    @Test
    void writeAsksOnceAndTrimsTheReply() {
        List<ChatCompletionCreateParams> asked = new ArrayList<>();
        NoteWriter writer = new NoteWriter(params -> {
            asked.add(params);
            return answer(" The release moves to Thursday. ");
        }, new Settings("test-model-1"));
        Note note = writer.write();
        assertEquals("The release moves to Thursday.", note.text());
        assertEquals("test-model-1", note.model());
        assertEquals(12L, note.inputTokens());
        assertEquals(4L, note.outputTokens());
        assertEquals(1, asked.size());
        assertEquals("test-model-1", asked.get(0).model().map(Object::toString).orElse(null));
    }

    @Test
    void settingsDefaultTheModel() {
        assertEquals("gpt-5-mini", Settings.from(Map.of()).model());
        assertEquals("other", Settings.from(Map.of("OPENAI_MODEL", "other")).model());
    }

    @Test
    void describeFallsBackToTheMessage() {
        assertEquals("the model call failed: boom", Cli.describe(new RuntimeException("boom")));
    }
}
