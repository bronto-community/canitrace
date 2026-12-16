// What every Java driver shares: starting the application, checking the layer's pipeline, and
// the exit.
//
// The Java counterpart of subjects/_shared/python/canitrace_driver.py and
// subjects/_shared/node/canitrace-driver.mjs (ADR-0013, ADR-0032). Each Java subject's image
// build copies it next to the subject's driver, in the package canitrace.driver. A driver declares
// its layers and scenarios and hands them to `run`, which starts the Spring Boot application,
// runs one scenario and exits as ADR-0013 describes:
//
// - 0 when the scenario went as scripted, 1 for any other outcome of the scenario,
// - 2 for an unknown scenario or layer,
// - 3 when the layer's telemetry is not set up as declared, or could not be exported.
//
// The driver sets up no telemetry itself (ADR-0029). The layer's dependencies, its bootstrap file
// (application.properties in the working directory, which Spring Boot reads) and its start
// command (`-javaagent` for L3-auto) do. A layer's check finds what that set-up installed, and the
// errors the OpenTelemetry SDK's exporters (java.util.logging) and Micrometer's OTLP registry
// (SLF4J) log are counted as failed exports. The Java agent's own exporters log inside the agent,
// to stderr, where the driver cannot count them.
//
// stdout gets one JSON line of facts the mock served, never message content.

package canitrace.driver;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.AppenderBase;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.composite.CompositeMeterRegistry;
import io.opentelemetry.sdk.OpenTelemetrySdk;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.logging.Handler;
import java.util.logging.LogRecord;
import java.util.logging.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.WebApplicationType;
import org.springframework.context.ConfigurableApplicationContext;

public final class CanitraceDriver {

    public static final String PROMPT = "Say hello.";
    /** tool.call: the question that makes the model ask for get_weather once (ADR-0033). */
    public static final String TOOL_PROMPT = "What is the weather in Paris?";
    /** agent.loop: the question for weather_agent, which asks for get_weather, then get_time. */
    public static final String AGENT_PROMPT = "What is the weather and the local time in Paris?";
    public static final String AGENT_NAME = "weather_agent";
    public static final String WEATHER_DESCRIPTION = "Get the current weather in a city.";
    public static final String TIME_DESCRIPTION = "Get the current local time in a city.";
    public static final String CITY_DESCRIPTION = "The city, for example Paris.";

    /** The scenarios' tool get_weather: a fixed, local function with no I/O (ADR-0033). */
    public static String getWeather(String city) {
        return "Sunny, 21 degrees Celsius in " + city + ".";
    }

    /** The scenarios' tool get_time: a fixed, local function with no I/O (ADR-0033). */
    public static String getTime(String city) {
        return "It is 14:00 in " + city + ".";
    }
    static final List<String> EXPORT_FAILURES = Collections.synchronizedList(new ArrayList<>());
    private static final String OTEL_LOGGER = "io.opentelemetry";
    private static final String OTLP_REGISTRY_LOGGER = "io.micrometer.registry.otlp";
    private static final String AGENT_CLASS = "io.opentelemetry.javaagent.OpenTelemetryAgent";
    /** Kept so that java.util.logging does not drop the logger and its handler. */
    private static final Logger OTEL_JUL = Logger.getLogger(OTEL_LOGGER);

    private CanitraceDriver() {}

    /** The layer's telemetry is not set up as declared. */
    public static final class SetupError extends RuntimeException {
        public SetupError(String message) {
            super(message);
        }
    }

    /** Checks that a layer's set-up took effect; throws SetupError if not. */
    @FunctionalInterface
    public interface Layer {
        void check(ConfigurableApplicationContext context);
    }

    /** Runs one scenario against the mock; returns the exit code. */
    @FunctionalInterface
    public interface Scenario {
        int run(ConfigurableApplicationContext context, String model) throws Exception;
    }

    /**
     * The OpenTelemetry SDK Spring Boot's starter set up (an OpenTelemetrySdk bean whose tracer
     * provider samples every trace) and Micrometer's OTLP registry, which exports the metrics.
     */
    public static void pipeline(ConfigurableApplicationContext context) {
        OpenTelemetrySdk sdk = context.getBeanProvider(OpenTelemetrySdk.class).getIfAvailable();
        if (sdk == null) {
            throw new SetupError("the OpenTelemetry SDK is not set up: no OpenTelemetrySdk bean");
        }
        String sampler = sdk.getSdkTracerProvider().getSampler().getDescription();
        if (!sampler.contains("AlwaysOnSampler") && !sampler.contains("TraceIdRatioBased{1.000000}")) {
            throw new SetupError("the tracer provider does not sample every trace: " + sampler);
        }
        List<String> registries = new ArrayList<>();
        for (MeterRegistry registry : context.getBeansOfType(MeterRegistry.class).values()) {
            registries.add(registry.getClass().getName());
            if (registry instanceof CompositeMeterRegistry composite) {
                composite.getRegistries().forEach(r -> registries.add(r.getClass().getName()));
            }
        }
        if (registries.stream().noneMatch(name -> name.endsWith(".OtlpMeterRegistry"))) {
            throw new SetupError("metrics are not exported over OTLP: registries " + registries);
        }
    }

    /** L3-auto: the OpenTelemetry Java agent is attached (its premain class was loaded). */
    public static void javaAgent() {
        try {
            Class.forName(AGENT_CLASS, false, ClassLoader.getSystemClassLoader());
        } catch (ClassNotFoundException error) {
            throw new SetupError("the OpenTelemetry Java agent is not attached");
        }
    }

    /** Errors and warnings of the exporters, logged by the SDK and by Micrometer, as failures. */
    static void watchErrors() {
        OTEL_JUL.addHandler(
                new Handler() {
                    @Override
                    public void publish(LogRecord record) {
                        if (record.getLevel().intValue() >= java.util.logging.Level.WARNING.intValue()
                                && record.getLoggerName().startsWith(OTEL_LOGGER + ".exporter")) {
                            EXPORT_FAILURES.add(record.getLoggerName() + ": " + record.getMessage());
                        }
                    }

                    @Override
                    public void flush() {}

                    @Override
                    public void close() {}
                });
        LoggerContext logging = (LoggerContext) LoggerFactory.getILoggerFactory();
        AppenderBase<ILoggingEvent> appender =
                new AppenderBase<>() {
                    @Override
                    protected void append(ILoggingEvent event) {
                        if (event.getLevel().isGreaterOrEqual(Level.WARN)) {
                            EXPORT_FAILURES.add(event.getLoggerName() + ": " + event.getFormattedMessage());
                        }
                    }
                };
        appender.setContext(logging);
        appender.start();
        logging.getLogger(OTLP_REGISTRY_LOGGER).addAppender(appender);
    }

    /** One JSON line on stdout, keys sorted: strings, numbers, null and lists of strings. */
    public static void report(Map<String, ?> facts) {
        StringBuilder line = new StringBuilder("{");
        for (Map.Entry<String, ?> entry : new TreeMap<>(facts).entrySet()) {
            if (line.length() > 1) {
                line.append(", ");
            }
            line.append(json(entry.getKey())).append(": ").append(json(entry.getValue()));
        }
        System.out.println(line.append("}"));
        System.out.flush();
    }

    private static String json(Object value) {
        if (value == null) {
            return "null";
        }
        if (value instanceof Number || value instanceof Boolean) {
            return value.toString();
        }
        if (value instanceof List<?> list) {
            List<String> items = new ArrayList<>();
            list.forEach(item -> items.add(json(item)));
            return "[" + String.join(", ", items) + "]";
        }
        StringBuilder quoted = new StringBuilder("\"");
        for (char c : value.toString().toCharArray()) {
            switch (c) {
                case '"' -> quoted.append("\\\"");
                case '\\' -> quoted.append("\\\\");
                default -> {
                    if (c < 0x20) {
                        quoted.append(String.format("\\u%04x", (int) c));
                    } else {
                        quoted.append(c);
                    }
                }
            }
        }
        return quoted.append('"').toString();
    }

    /**
     * Start the application with the driver's own settings (``defaults``, the lowest-precedence
     * properties: what the application's code would set), check the baked-in layer, run the
     * scenario the runner asked for, close the application (which flushes its exporters). The
     * exit code.
     */
    static int execute(
            Class<?> application,
            Map<String, Object> defaults,
            Map<String, Layer> layers,
            Map<String, Scenario> scenarios) {
        String layer = System.getenv().getOrDefault("CANITRACE_LAYER", "");
        String scenario = System.getenv().getOrDefault("CANITRACE_SCENARIO", "");
        if (!layers.containsKey(layer) || !scenarios.containsKey(scenario)) {
            System.err.printf("unknown layer \"%s\" or scenario \"%s\"%n", layer, scenario);
            return 2;
        }
        SpringApplication app = new SpringApplication(application);
        app.setWebApplicationType(WebApplicationType.NONE);
        app.setDefaultProperties(defaults);
        ConfigurableApplicationContext context = app.run();
        watchErrors();
        int code;
        try {
            layers.get(layer).check(context);
            code = scenarios.get(scenario).run(context, System.getenv("CANITRACE_REQUEST_MODEL"));
        } catch (SetupError error) {
            System.err.println(error.getMessage());
            code = 3;
        } catch (Exception error) {
            error.printStackTrace();
            code = 1;
        } finally {
            SpringApplication.exit(context);
        }
        if (!EXPORT_FAILURES.isEmpty()) {
            System.err.println("telemetry not exported: " + EXPORT_FAILURES);
            return 3;
        }
        return code;
    }

    /** `execute`, then exit with its code. */
    public static void run(
            Class<?> application,
            Map<String, Object> defaults,
            Map<String, Layer> layers,
            Map<String, Scenario> scenarios) {
        System.exit(execute(application, defaults, layers, scenarios));
    }
}
