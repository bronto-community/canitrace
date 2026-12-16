// Driver for spring-ai-java: runs one canitrace scenario against the mock (ADR-0011, ADR-0013,
// ADR-0032).
//
// A Spring Boot command-line application that makes one non-streamed chat call per model call
// through Spring AI's ChatClient over its OpenAI chat model, the same calls as openai-python's
// driver. Spring AI's OpenAI support reads OPENAI_BASE_URL and OPENAI_API_KEY (the mock) itself;
// the application sets what openai-python's driver sets in code: no retries, so a 429 stays one
// request, and a 30 second timeout. The rest of the sandbox wiring comes from the environment:
// OTEL_EXPORTER_OTLP_ENDPOINT and OTEL_SERVICE_NAME (Spring Boot maps both),
// CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the
// image). Starting the application, the pipeline check, the exit codes and the flush at exit are
// shared with every Java driver (CanitraceDriver.java, from subjects/_shared/java).
//
// Each layer's set-up is declared in subject.toml (ADR-0029); the driver only checks it took
// effect.
//
// - L0: Spring AI's own observations (Micrometer), exported by Spring Boot's OpenTelemetry
//   starter with the set-up file application.properties. The driver checks the pipeline.
// - L1: L0 with every Spring AI observation content option on, through the layer's
//   configuration (environment variables Spring Boot binds). The driver checks each is bound.
// - L3-auto: L0 plus the OpenTelemetry Java agent (`-javaagent`). The driver checks the agent is
//   attached and L0's pipeline is still there; which instrumentations the agent brings is what is
//   measured.

package canitrace.driver;

import static canitrace.driver.CanitraceDriver.AGENT_PROMPT;
import static canitrace.driver.CanitraceDriver.PROMPT;
import static canitrace.driver.CanitraceDriver.TOOL_PROMPT;

import canitrace.driver.CanitraceDriver.Layer;
import canitrace.driver.CanitraceDriver.Scenario;
import canitrace.driver.CanitraceDriver.SetupError;
import com.openai.errors.RateLimitException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.chat.metadata.Usage;
import org.springframework.ai.chat.model.ChatResponse;
import org.springframework.ai.chat.model.Generation;
import org.springframework.ai.chat.prompt.ChatOptions;
import org.springframework.ai.tool.annotation.Tool;
import org.springframework.ai.tool.annotation.ToolParam;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.ConfigurableApplicationContext;

@SpringBootApplication
public class Driver {

    /** What the application sets in code: one request per call, a 30 second timeout. */
    static final Map<String, Object> DEFAULTS =
            Map.of("spring.ai.openai.max-retries", "0", "spring.ai.openai.timeout", "30s");

    /** Every Spring AI observation content option, which L1 turns on. */
    static final List<String> CONTENT_OPTIONS =
            List.of(
                    "spring.ai.chat.observations.log-prompt",
                    "spring.ai.chat.observations.log-completion",
                    "spring.ai.chat.observations.include-error-logging",
                    "spring.ai.chat.client.observations.log-prompt",
                    "spring.ai.chat.client.observations.log-completion",
                    "spring.ai.tools.observations.include-content");

    /** L1: L0 with every content option bound to true. */
    static void nativeMaximum(ConfigurableApplicationContext context) {
        CanitraceDriver.pipeline(context);
        List<String> off = new ArrayList<>();
        for (String option : CONTENT_OPTIONS) {
            if (!context.getEnvironment().getProperty(option, Boolean.class, false)) {
                off.add(option);
            }
        }
        if (!off.isEmpty()) {
            throw new SetupError("Spring AI content options are not on: " + off);
        }
    }

    /** L3-auto: the Java agent, next to L0's pipeline. */
    static void zeroCode(ConfigurableApplicationContext context) {
        CanitraceDriver.javaAgent();
        CanitraceDriver.pipeline(context);
    }

    static ChatResponse call(ConfigurableApplicationContext context, String model) {
        ChatClient client = context.getBean(ChatClient.Builder.class).build();
        return client.prompt().user(PROMPT).options(ChatOptions.builder().model(model)).call().chatResponse();
    }

    static int chat(ConfigurableApplicationContext context, String model) {
        ChatResponse response = call(context, model);
        if (response == null) {
            throw new IllegalStateException("no chat response");
        }
        Usage usage = response.getMetadata().getUsage();
        List<String> finishReasons = new ArrayList<>();
        for (Generation generation : response.getResults()) {
            finishReasons.add(generation.getMetadata().getFinishReason());
        }
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("id", response.getMetadata().getId());
        facts.put("model", response.getMetadata().getModel());
        facts.put("finish_reasons", finishReasons);
        facts.put("prompt_tokens", usage.getPromptTokens());
        facts.put("cached_tokens", usage.getCacheReadInputTokens());
        facts.put("completion_tokens", usage.getCompletionTokens());
        CanitraceDriver.report(facts);
        return 0;
    }

    static int chatRateLimited(ConfigurableApplicationContext context, String model) throws Exception {
        try {
            call(context, model);
        } catch (RuntimeException error) {
            for (Throwable cause = error; cause != null; cause = cause.getCause()) {
                if (cause instanceof RateLimitException limited) {
                    Map<String, Object> facts = new HashMap<>();
                    facts.put("outcome", "rate_limited");
                    facts.put("status", limited.statusCode());
                    facts.put("code", limited.code().orElse(null));
                    CanitraceDriver.report(facts);
                    return 0;
                }
            }
            throw error;
        }
        CanitraceDriver.report(Map.of("outcome", "unexpected_success"));
        return 1;
    }

    /** get_weather as a Spring AI tool method; records the tools the model had run. */
    public static class WeatherTools {
        final List<String> called = Collections.synchronizedList(new ArrayList<>());

        @Tool(name = "get_weather", description = CanitraceDriver.WEATHER_DESCRIPTION)
        public String getWeather(@ToolParam(description = CanitraceDriver.CITY_DESCRIPTION) String city) {
            called.add("get_weather");
            return CanitraceDriver.getWeather(city);
        }
    }

    /**
     * get_weather and get_time as Spring AI tool methods. Spring AI reads only the methods a class
     * declares itself (MethodToolCallbackProvider), so both are declared here.
     */
    public static class WeatherAndTimeTools {
        final List<String> called = Collections.synchronizedList(new ArrayList<>());

        @Tool(name = "get_weather", description = CanitraceDriver.WEATHER_DESCRIPTION)
        public String getWeather(@ToolParam(description = CanitraceDriver.CITY_DESCRIPTION) String city) {
            called.add("get_weather");
            return CanitraceDriver.getWeather(city);
        }

        @Tool(name = "get_time", description = CanitraceDriver.TIME_DESCRIPTION)
        public String getTime(@ToolParam(description = CanitraceDriver.CITY_DESCRIPTION) String city) {
            called.add("get_time");
            return CanitraceDriver.getTime(city);
        }
    }

    /** One ChatClient call with tools: Spring AI's tool calling advisor, which ChatClient registers
     * by default, sends the tools on every request, runs the tools the model asks for and calls the
     * model again until it answers. */
    static int withTools(
            ConfigurableApplicationContext context,
            String model,
            String prompt,
            Object tools,
            List<String> called,
            List<String> expected) {
        ChatClient client = context.getBean(ChatClient.Builder.class).build();
        ChatResponse response = client.prompt()
                .user(prompt)
                .tools(tools)
                .options(ChatOptions.builder().model(model))
                .call()
                .chatResponse();
        if (response == null) {
            throw new IllegalStateException("no chat response");
        }
        String finishReason = response.getResult().getMetadata().getFinishReason();
        Map<String, Object> facts = new HashMap<>();
        facts.put("outcome", "completed");
        facts.put("id", response.getMetadata().getId());
        facts.put("finish_reason", finishReason);
        facts.put("tools_called", List.copyOf(called));
        CanitraceDriver.report(facts);
        return called.equals(expected) ? 0 : 1;
    }

    /** tool.call: one tool round trip through Spring AI's normal tool API, a @Tool method passed to
     * ChatClient. */
    static int toolCall(ConfigurableApplicationContext context, String model) {
        WeatherTools tools = new WeatherTools();
        return withTools(context, model, TOOL_PROMPT, tools, tools.called, List.of("get_weather"));
    }

    /**
     * agent.loop: Spring AI's tool loop, ChatClient with both tools. Spring AI 2.1.0 has no agent
     * type: the loop is the ChatClient's tool calling advisor (ToolCallingAdvisor), so no agent
     * name is set anywhere.
     */
    static int agentLoop(ConfigurableApplicationContext context, String model) {
        WeatherAndTimeTools tools = new WeatherAndTimeTools();
        return withTools(
                context, model, AGENT_PROMPT, tools, tools.called, List.of("get_weather", "get_time"));
    }

    public static void main(String[] args) {
        Map<String, Layer> layers =
                Map.of("L0", CanitraceDriver::pipeline, "L1", Driver::nativeMaximum, "L3-auto", Driver::zeroCode);
        Map<String, Scenario> scenarios = Map.of(
                "agent.loop", Driver::agentLoop,
                "chat.basic", Driver::chat,
                "chat.cached", Driver::chat,
                "chat.error", Driver::chatRateLimited,
                "tool.call", Driver::toolCall);
        CanitraceDriver.run(Driver.class, DEFAULTS, layers, scenarios);
    }
}
