// Driver for openai-java: runs one canitrace scenario against the mock (ADR-0011, ADR-0013,
// ADR-0032).
//
// A plain Java command-line application that makes one non-streamed Chat Completions request per
// model call with the official OpenAI Java SDK, the same calls as openai-python's driver. The
// client is built from the environment (OPENAI_BASE_URL and OPENAI_API_KEY, the mock), with what
// openai-python's driver sets in code: no retries, so a 429 stays one request, and a 30 second
// timeout. The rest of the sandbox wiring comes from the environment: OTEL_EXPORTER_OTLP_ENDPOINT
// and OTEL_SERVICE_NAME (the OpenTelemetry SDK's autoconfigure module reads both),
// CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the
// image). Loading the set-up class, the pipeline check, the exit codes and the flush at exit are
// shared with every plain Java driver (CanitraceSdkDriver.java, from subjects/_shared/java).
//
// Each layer's set-up is declared in subject.toml (ADR-0029); the driver only checks it took
// effect.
//
// - L0: the SDK, which has no telemetry of its own, in an application whose set-up class
//   (subjects/_shared/java/Telemetry.java) initializes the OpenTelemetry SDK with its
//   autoconfigure module as the global OpenTelemetry. The driver checks the pipeline.
// - L1: L0 with the SDK's debug logging (OPENAI_LOG=debug). The driver checks the SDK reads it.
// - L3-auto: L0's application without its set-up class, plus the OpenTelemetry Java agent
//   (`-javaagent`), which sets the SDK up. The driver checks the agent is attached; which
//   instrumentations the agent applies is what is measured.

package canitrace.driver;

import static canitrace.driver.CanitraceSdkDriver.AGENT_PROMPT;
import static canitrace.driver.CanitraceSdkDriver.CITY_DESCRIPTION;
import static canitrace.driver.CanitraceSdkDriver.PROMPT;
import static canitrace.driver.CanitraceSdkDriver.TOOL_PROMPT;

import canitrace.driver.CanitraceSdkDriver.Layer;
import canitrace.driver.CanitraceSdkDriver.Scenario;
import canitrace.driver.CanitraceSdkDriver.SetupError;
import com.fasterxml.jackson.annotation.JsonClassDescription;
import com.fasterxml.jackson.annotation.JsonPropertyDescription;
import com.fasterxml.jackson.annotation.JsonTypeName;
import com.openai.client.OpenAIClient;
import com.openai.client.okhttp.OpenAIOkHttpClient;
import com.openai.core.LogLevel;
import com.openai.errors.RateLimitException;
import com.openai.helpers.ChatCompletionToolRunner;
import com.openai.models.chat.completions.ChatCompletion;
import com.openai.models.chat.completions.ChatCompletionCreateParams;
import com.openai.models.chat.completions.ChatCompletionMessage;
import com.openai.models.chat.completions.ChatCompletionMessageFunctionToolCall;
import com.openai.models.chat.completions.ChatCompletionMessageParam;
import com.openai.models.chat.completions.ChatCompletionMessageToolCall;
import com.openai.models.chat.completions.ChatCompletionToolMessageParam;
import com.openai.models.completions.CompletionUsage;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class Driver {

    /** The application's client: from the environment, one request per call, 30 seconds. */
    static OpenAIClient client() {
        return OpenAIOkHttpClient.builder()
                .fromEnv()
                .maxRetries(0)
                .timeout(Duration.ofSeconds(30))
                .build();
    }

    /** L1: L0 with the SDK's own logging at debug, read from OPENAI_LOG. */
    static void nativeMaximum() {
        CanitraceSdkDriver.pipeline();
        if (LogLevel.Companion.fromEnv() != LogLevel.DEBUG) {
            throw new SetupError("the SDK's log level is not debug: " + LogLevel.Companion.fromEnv());
        }
    }

    static ChatCompletion create(String model) {
        ChatCompletionCreateParams params =
                ChatCompletionCreateParams.builder().model(model).addUserMessage(PROMPT).build();
        return client().chat().completions().create(params);
    }

    static int chat(String model) {
        ChatCompletion completion = create(model);
        List<String> finishReasons = new ArrayList<>();
        for (ChatCompletion.Choice choice : completion.choicesOrThrow()) {
            finishReasons.add(choice.finishReason().map(Object::toString).orElse(null));
        }
        CompletionUsage usage = completion.usage().orElse(null);
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("id", completion.id().orElse(null));
        facts.put("model", completion.model().orElse(null));
        facts.put("finish_reasons", finishReasons);
        facts.put("prompt_tokens", usage == null ? null : usage.promptTokens().orElse(null));
        facts.put(
                "cached_tokens",
                usage == null
                        ? null
                        : usage.promptTokensDetails().flatMap(d -> d.cachedTokens()).orElse(null));
        facts.put("completion_tokens", usage == null ? null : usage.completionTokens().orElse(null));
        CanitraceSdkDriver.report(facts);
        return 0;
    }

    static int chatRateLimited(String model) {
        try {
            create(model);
        } catch (RateLimitException limited) {
            Map<String, Object> facts = new HashMap<>();
            facts.put("outcome", "rate_limited");
            facts.put("status", limited.statusCode());
            facts.put("code", limited.code().orElse(null));
            CanitraceSdkDriver.report(facts);
            return 0;
        }
        CanitraceSdkDriver.report(Map.of("outcome", "unexpected_success"));
        return 1;
    }

    /** get_weather's arguments; the SDK derives the tool's name, description and schema from it. */
    @JsonTypeName("get_weather")
    @JsonClassDescription(CanitraceSdkDriver.WEATHER_DESCRIPTION)
    public static class GetWeather {
        @JsonPropertyDescription(CITY_DESCRIPTION)
        public String city;
    }

    /** get_time's arguments, as for get_weather. */
    @JsonTypeName("get_time")
    @JsonClassDescription(CanitraceSdkDriver.TIME_DESCRIPTION)
    public static class GetTime {
        @JsonPropertyDescription(CITY_DESCRIPTION)
        public String city;
    }

    static String finishReason(ChatCompletion completion) {
        return completion.choicesOrThrow().get(0).finishReason().map(Object::toString).orElse(null);
    }

    /**
     * tool.call: one tool round trip, the application running the tool, as the SDK's function
     * calling guide shows it with chat completions: the tool derived from a class with
     * {@code addTool(Class)} on every request, the assistant message appended, then one tool
     * message per call.
     */
    static int toolCall(String model) {
        OpenAIClient openai = client();
        ChatCompletionCreateParams.Builder params =
                ChatCompletionCreateParams.builder().model(model).addUserMessage(TOOL_PROMPT).addTool(GetWeather.class);
        ChatCompletion first = openai.chat().completions().create(params.build());
        ChatCompletionMessage message = first.choicesOrThrow().get(0).messageOrThrow();
        params.addMessage(message);
        int results = 0;
        for (ChatCompletionMessageToolCall call : message.toolCalls().orElse(List.of())) {
            ChatCompletionMessageFunctionToolCall function = call.asFunction();
            GetWeather arguments = function.function().orElseThrow().arguments(GetWeather.class);
            params.addMessage(ChatCompletionToolMessageParam.builder()
                    .toolCallId(function.id().orElseThrow())
                    .content(CanitraceSdkDriver.getWeather(arguments.city))
                    .build());
            results++;
        }
        ChatCompletion second = openai.chat().completions().create(params.build());
        List<String> finishReasons = List.of(finishReason(first), finishReason(second));
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("ids", List.of(first.id().orElse(""), second.id().orElse("")));
        facts.put("finish_reasons", finishReasons);
        facts.put("tool_results", results);
        CanitraceSdkDriver.report(facts);
        return finishReasons.equals(List.of("tool_calls", "stop")) && results == 1 ? 0 : 1;
    }

    /**
     * agent.loop: {@code ChatCompletionToolRunner}, the SDK's documented automatic tool runner
     * for chat completions (openai-java 5.2.0, com.openai.helpers; docs/chat-tool-runner.md),
     * not under a beta package. It runs both tools until the model answers. The SDK has no
     * agent, so no agent name is set anywhere.
     */
    static int agentLoop(String model) {
        ChatCompletionToolRunner runner = ChatCompletionToolRunner.builder()
                .client(client())
                .addTool(GetWeather.class, arguments -> CanitraceSdkDriver.getWeather(arguments.city))
                .addTool(GetTime.class, arguments -> CanitraceSdkDriver.getTime(arguments.city))
                .build();
        ChatCompletionToolRunner.Result result = runner.run(ChatCompletionCreateParams.builder()
                .model(model)
                .addUserMessage(AGENT_PROMPT)
                .build());
        int results = 0;
        for (ChatCompletionMessageParam message : result.messages()) {
            results += message.isTool() ? 1 : 0;
        }
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("id", result.completion().id().orElse(null));
        facts.put("finish_reason", finishReason(result.completion()));
        facts.put("tool_results", results);
        CanitraceSdkDriver.report(facts);
        return "stop".equals(finishReason(result.completion())) && results == 2 ? 0 : 1;
    }

    public static void main(String[] args) {
        Map<String, Layer> layers =
                Map.of(
                        "L0", CanitraceSdkDriver::pipeline,
                        "L1", Driver::nativeMaximum,
                        "L3-auto", CanitraceSdkDriver::javaAgent);
        Map<String, Scenario> scenarios = Map.of(
                "agent.loop", Driver::agentLoop,
                "chat.basic", Driver::chat,
                "chat.cached", Driver::chat,
                "chat.error", Driver::chatRateLimited,
                "tool.call", Driver::toolCall);
        CanitraceSdkDriver.run(layers, scenarios);
    }
}
