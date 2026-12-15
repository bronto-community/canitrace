package notes;

import com.openai.client.OpenAIClient;
import com.openai.client.okhttp.OpenAIOkHttpClient;
import com.openai.models.chat.completions.ChatCompletion;
import com.openai.models.chat.completions.ChatCompletionCreateParams;
import com.openai.models.chat.completions.ChatCompletionMessage;
import com.openai.models.completions.CompletionUsage;
import java.time.Duration;
import java.util.List;
import java.util.function.Function;

/** The one model call this application makes. */
public class NoteWriter {

    static final String PROMPT = "Write one sentence telling the team that this week's release moves to Thursday.";

    private final Function<ChatCompletionCreateParams, ChatCompletion> create;
    private final Settings settings;

    public NoteWriter(OpenAIClient client, Settings settings) {
        this(params -> client.chat().completions().create(params), settings);
    }

    NoteWriter(Function<ChatCompletionCreateParams, ChatCompletion> create, Settings settings) {
        this.create = create;
        this.settings = settings;
    }

    /** The client: key and base URL from the environment, one request per call, 30 seconds. */
    static OpenAIClient client() {
        return OpenAIOkHttpClient.builder()
                .fromEnv()
                .maxRetries(0)
                .timeout(Duration.ofSeconds(30))
                .build();
    }

    static ChatCompletionCreateParams params(Settings settings) {
        return ChatCompletionCreateParams.builder()
                .model(settings.model())
                .addUserMessage(PROMPT)
                .build();
    }

    public Note write() {
        ChatCompletion completion = create.apply(params(settings));
        String text = completion.choices().orElse(List.of()).stream()
                .findFirst()
                .flatMap(ChatCompletion.Choice::message)
                .flatMap(ChatCompletionMessage::content)
                .orElse("");
        CompletionUsage usage = completion.usage().orElse(null);
        return new Note(
                text.strip(),
                completion.model().orElse(null),
                usage == null ? null : usage.promptTokens().orElse(null),
                usage == null ? null : usage.completionTokens().orElse(null));
    }
}
