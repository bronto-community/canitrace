// Driver for bedrock-java: runs one canitrace scenario against the mock (ADR-0011, ADR-0013,
// ADR-0022, ADR-0032).
//
// A plain Java command-line application that makes one Converse call per model call with the AWS
// SDK for Java 2.x Bedrock Runtime client, the same call as bedrock-python's driver. The SDK reads
// its region (AWS_REGION), the per-service endpoint (AWS_ENDPOINT_URL_BEDROCK_RUNTIME, the mock)
// and the credentials from the environment; the application sets what bedrock-python's driver
// sets in code: one attempt, so a 429 stays one request, and a 30 second timeout. The rest of the
// sandbox wiring comes from the environment: OTEL_EXPORTER_OTLP_ENDPOINT and OTEL_SERVICE_NAME
// (the OpenTelemetry SDK's autoconfigure module reads both), CANITRACE_SCENARIO and
// CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the image). Loading the
// set-up class, the pipeline check, the exit codes and the flush at exit are shared with every
// plain Java driver (CanitraceSdkDriver.java, from subjects/_shared/java).
//
// Each layer's set-up is declared in subject.toml (ADR-0029); the driver only checks it took
// effect.
//
// - L0: the SDK, which has no OpenTelemetry support and no telemetry setting, in an application
//   whose set-up class (subjects/_shared/java/Telemetry.java) initializes the OpenTelemetry SDK
//   with its autoconfigure module as the global OpenTelemetry. The driver checks the pipeline.
// - L3: L0 plus the OpenTelemetry project's AWS SDK instrumentation in its autoconfigure form,
//   which the AWS SDK loads as a global execution interceptor and which uses the global
//   OpenTelemetry. The driver checks both.
// - L3-auto: L0's application without its set-up class, plus the OpenTelemetry Java agent
//   (`-javaagent`), which sets the SDK up. The driver checks the agent is attached; which
//   instrumentations the agent applies is what is measured.

package canitrace.driver;

import static canitrace.driver.CanitraceSdkDriver.CITY_DESCRIPTION;
import static canitrace.driver.CanitraceSdkDriver.PROMPT;
import static canitrace.driver.CanitraceSdkDriver.TOOL_PROMPT;
import static canitrace.driver.CanitraceSdkDriver.WEATHER_DESCRIPTION;

import canitrace.driver.CanitraceSdkDriver.Layer;
import canitrace.driver.CanitraceSdkDriver.Scenario;
import canitrace.driver.CanitraceSdkDriver.SetupError;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import software.amazon.awssdk.awscore.retry.AwsRetryStrategy;
import software.amazon.awssdk.core.document.Document;
import software.amazon.awssdk.services.bedrockruntime.BedrockRuntimeClient;
import software.amazon.awssdk.services.bedrockruntime.model.BedrockRuntimeException;
import software.amazon.awssdk.services.bedrockruntime.model.ContentBlock;
import software.amazon.awssdk.services.bedrockruntime.model.ConversationRole;
import software.amazon.awssdk.services.bedrockruntime.model.ConverseResponse;
import software.amazon.awssdk.services.bedrockruntime.model.Message;
import software.amazon.awssdk.services.bedrockruntime.model.ThrottlingException;
import software.amazon.awssdk.services.bedrockruntime.model.TokenUsage;
import software.amazon.awssdk.services.bedrockruntime.model.Tool;
import software.amazon.awssdk.services.bedrockruntime.model.ToolConfiguration;
import software.amazon.awssdk.services.bedrockruntime.model.ToolInputSchema;
import software.amazon.awssdk.services.bedrockruntime.model.ToolResultBlock;
import software.amazon.awssdk.services.bedrockruntime.model.ToolResultContentBlock;
import software.amazon.awssdk.services.bedrockruntime.model.ToolResultStatus;
import software.amazon.awssdk.services.bedrockruntime.model.ToolSpecification;
import software.amazon.awssdk.services.bedrockruntime.model.ToolUseBlock;

public class Driver {

    static final int MAX_TOKENS = 64;
    /** Where the AWS SDK finds its global execution interceptors. */
    static final String GLOBAL_INTERCEPTORS = "software/amazon/awssdk/global/handlers/execution.interceptors";
    static final String INTERCEPTOR =
            "io.opentelemetry.instrumentation.awssdk.v2_2.autoconfigure.TracingExecutionInterceptor";

    /** L3: L0's pipeline, and the instrumentation's interceptor is registered. */
    static void community() {
        CanitraceSdkDriver.pipeline();
        boolean registered = false;
        try {
            for (URL url : Collections.list(Driver.class.getClassLoader().getResources(GLOBAL_INTERCEPTORS))) {
                try (InputStream in = url.openStream()) {
                    registered |= new String(in.readAllBytes(), StandardCharsets.UTF_8).contains(INTERCEPTOR);
                }
            }
        } catch (IOException error) {
            throw new SetupError("cannot read the AWS SDK's global interceptors: " + error);
        }
        if (!registered) {
            throw new SetupError("the AWS SDK instrumentation is not registered: no " + INTERCEPTOR);
        }
    }

    /** The application's client: one attempt per call, 30 seconds. */
    static BedrockRuntimeClient client() {
        return BedrockRuntimeClient.builder()
                .overrideConfiguration(c -> c.retryStrategy(AwsRetryStrategy.doNotRetry())
                        .apiCallTimeout(Duration.ofSeconds(30)))
                .build();
    }

    static ConverseResponse converse(String model) {
        try (BedrockRuntimeClient client = client()) {
            return client.converse(request -> request.modelId(model)
                    .messages(Message.builder()
                            .role(ConversationRole.USER)
                            .content(ContentBlock.fromText(PROMPT))
                            .build())
                    .inferenceConfig(config -> config.maxTokens(MAX_TOKENS)));
        }
    }

    static int chat(String model) {
        ConverseResponse response = converse(model);
        TokenUsage usage = response.usage();
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("stop_reason", response.stopReasonAsString());
        facts.put("input_tokens", usage.inputTokens());
        facts.put("cache_read_input_tokens", usage.cacheReadInputTokens());
        facts.put("output_tokens", usage.outputTokens());
        CanitraceSdkDriver.report(facts);
        return 0;
    }

    static int chatThrottled(String model) {
        try {
            converse(model);
        } catch (BedrockRuntimeException error) {
            int status = error.statusCode();
            String code = error.awsErrorDetails().errorCode();
            Map<String, Object> facts = new HashMap<>();
            facts.put("outcome", "throttled");
            facts.put("status", status);
            facts.put("code", code);
            CanitraceSdkDriver.report(facts);
            return status == 429 && error instanceof ThrottlingException ? 0 : 1;
        }
        CanitraceSdkDriver.report(Map.of("outcome", "unexpected_success"));
        return 1;
    }

    /** get_weather, declared with a JSON schema for its input. */
    static final ToolConfiguration TOOL_CONFIG = ToolConfiguration.builder()
            .tools(Tool.fromToolSpec(ToolSpecification.builder()
                    .name("get_weather")
                    .description(WEATHER_DESCRIPTION)
                    .inputSchema(ToolInputSchema.fromJson(Document.mapBuilder()
                            .putString("type", "object")
                            .putDocument("properties", Document.mapBuilder()
                                    .putDocument("city", Document.mapBuilder()
                                            .putString("type", "string")
                                            .putString("description", CITY_DESCRIPTION)
                                            .build())
                                    .build())
                            .putList("required", List.of(Document.fromString("city")))
                            .build()))
                    .build()))
            .build();

    /**
     * tool.call: one tool round trip, the application running the tool, as the Converse API's
     * tool use guide shows it: the tool configuration on every request, the model's message
     * appended, then a user message with one toolResult per toolUse.
     */
    static int toolCall(String model) {
        try (BedrockRuntimeClient client = client()) {
            List<Message> messages = new ArrayList<>();
            messages.add(Message.builder()
                    .role(ConversationRole.USER)
                    .content(ContentBlock.fromText(TOOL_PROMPT))
                    .build());
            ConverseResponse first = client.converse(request -> request.modelId(model)
                    .messages(messages)
                    .toolConfig(TOOL_CONFIG)
                    .inferenceConfig(config -> config.maxTokens(MAX_TOKENS)));
            Message reply = first.output().message();
            List<ContentBlock> results = new ArrayList<>();
            for (ContentBlock block : reply.content()) {
                ToolUseBlock use = block.toolUse();
                if (use == null) {
                    continue;
                }
                String city = use.input().asMap().get("city").asString();
                results.add(ContentBlock.fromToolResult(ToolResultBlock.builder()
                        .toolUseId(use.toolUseId())
                        .content(ToolResultContentBlock.fromText(CanitraceSdkDriver.getWeather(city)))
                        .status(ToolResultStatus.SUCCESS)
                        .build()));
            }
            messages.add(reply);
            messages.add(Message.builder().role(ConversationRole.USER).content(results).build());
            ConverseResponse second = client.converse(request -> request.modelId(model)
                    .messages(messages)
                    .toolConfig(TOOL_CONFIG)
                    .inferenceConfig(config -> config.maxTokens(MAX_TOKENS)));
            List<String> stopReasons = List.of(first.stopReasonAsString(), second.stopReasonAsString());
            Map<String, Object> facts = new HashMap<>();
            facts.put("outcome", "completed");
            facts.put("stop_reasons", stopReasons);
            facts.put("tool_results", results.size());
            CanitraceSdkDriver.report(facts);
            return stopReasons.equals(List.of("tool_use", "end_turn")) && results.size() == 1 ? 0 : 1;
        }
    }

    public static void main(String[] args) {
        Map<String, Layer> layers = Map.of(
                "L0", CanitraceSdkDriver::pipeline, "L3", Driver::community, "L3-auto", CanitraceSdkDriver::javaAgent);
        Map<String, Scenario> scenarios = Map.of(
                "chat.basic", Driver::chat,
                "chat.cached", Driver::chat,
                "chat.error", Driver::chatThrottled,
                "tool.call", Driver::toolCall);
        CanitraceSdkDriver.run(layers, scenarios);
    }
}
