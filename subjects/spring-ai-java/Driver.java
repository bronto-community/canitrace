// Driver for spring-ai-java: runs one canitrace scenario against the mock (ADR-0011, ADR-0013,
// ADR-0032).
//
// A Spring Boot command-line application that makes one non-streamed chat call per scenario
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

import static canitrace.driver.CanitraceDriver.PROMPT;

import canitrace.driver.CanitraceDriver.Layer;
import canitrace.driver.CanitraceDriver.Scenario;
import canitrace.driver.CanitraceDriver.SetupError;
import com.openai.errors.RateLimitException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.springframework.ai.chat.client.ChatClient;
import org.springframework.ai.chat.metadata.Usage;
import org.springframework.ai.chat.model.ChatResponse;
import org.springframework.ai.chat.model.Generation;
import org.springframework.ai.chat.prompt.ChatOptions;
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

    public static void main(String[] args) {
        Map<String, Layer> layers =
                Map.of("L0", CanitraceDriver::pipeline, "L1", Driver::nativeMaximum, "L3-auto", Driver::zeroCode);
        Map<String, Scenario> scenarios =
                Map.of("chat.basic", Driver::chat, "chat.cached", Driver::chat, "chat.error", Driver::chatRateLimited);
        CanitraceDriver.run(Driver.class, DEFAULTS, layers, scenarios);
    }
}
