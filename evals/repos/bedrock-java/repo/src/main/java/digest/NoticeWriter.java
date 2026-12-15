package digest;

import java.time.Duration;
import java.util.function.Function;
import software.amazon.awssdk.awscore.retry.AwsRetryStrategy;
import software.amazon.awssdk.services.bedrockruntime.BedrockRuntimeClient;
import software.amazon.awssdk.services.bedrockruntime.model.ContentBlock;
import software.amazon.awssdk.services.bedrockruntime.model.ConversationRole;
import software.amazon.awssdk.services.bedrockruntime.model.ConverseRequest;
import software.amazon.awssdk.services.bedrockruntime.model.ConverseResponse;
import software.amazon.awssdk.services.bedrockruntime.model.Message;
import software.amazon.awssdk.services.bedrockruntime.model.TokenUsage;

/** The one model call this application makes. */
public class NoticeWriter {

    static final String PROMPT = "Write one sentence telling residents that the lift is out of service on Monday morning.";

    private final Function<ConverseRequest, ConverseResponse> converse;
    private final Settings settings;

    public NoticeWriter(BedrockRuntimeClient client, Settings settings) {
        this(client::converse, settings);
    }

    NoticeWriter(Function<ConverseRequest, ConverseResponse> converse, Settings settings) {
        this.converse = converse;
        this.settings = settings;
    }

    /** The client: region, credentials and endpoint from the environment, one attempt, 30 s. */
    static BedrockRuntimeClient client() {
        return BedrockRuntimeClient.builder()
                .overrideConfiguration(c -> c.retryStrategy(AwsRetryStrategy.doNotRetry())
                        .apiCallTimeout(Duration.ofSeconds(30)))
                .build();
    }

    static ConverseRequest request(Settings settings) {
        return ConverseRequest.builder()
                .modelId(settings.modelId())
                .messages(Message.builder()
                        .role(ConversationRole.USER)
                        .content(ContentBlock.fromText(PROMPT))
                        .build())
                .inferenceConfig(config -> config.maxTokens(settings.maxTokens()))
                .build();
    }

    public Notice write() {
        ConverseResponse response = converse.apply(request(settings));
        StringBuilder text = new StringBuilder();
        if (response.output() != null && response.output().message() != null) {
            for (ContentBlock block : response.output().message().content()) {
                if (block.text() != null) {
                    text.append(block.text());
                }
            }
        }
        TokenUsage usage = response.usage();
        return new Notice(
                text.toString().strip(),
                settings.modelId(),
                usage == null ? null : usage.inputTokens(),
                usage == null ? null : usage.outputTokens());
    }
}
