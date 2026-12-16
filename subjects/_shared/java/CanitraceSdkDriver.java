// What every plain Java driver shares: loading the layer's set-up class, checking the layer's
// pipeline, flushing it, and the exit.
//
// The plain-Java counterpart of subjects/_shared/python/canitrace_driver.py and
// subjects/_shared/node/canitrace-driver.mjs (ADR-0013, ADR-0032 and its 2026-12-14 amendment),
// for subjects whose application is a plain Java program with the OpenTelemetry SDK's
// autoconfigure module as its pipeline (`runtime.pipeline = "sdk"`); CanitraceDriver.java is the
// Spring Boot one. Each such subject's image build copies it next to the subject's driver, in the
// package canitrace.driver. A driver declares its layers and scenarios and hands them to `run`,
// which runs one scenario and exits as ADR-0013 describes:
//
// - 0 when the scenario went as scripted, 1 for any other outcome of the scenario,
// - 2 for an unknown scenario or layer,
// - 3 when the layer's telemetry is not set up as declared, or could not be exported or flushed.
//
// The driver sets up no telemetry itself (ADR-0029). The layer's declared set-up does: its
// bootstrap, a set-up class in the package `telemetry` compiled into the application, which
// `execute` loads by the name CANITRACE_BOOTSTRAP gives before anything else runs, as an
// application initializes its telemetry first; or its start command (`-javaagent` for L3-auto). A
// layer's check finds what that set-up installed. Errors and warnings the SDK's exporters log
// (java.util.logging) count as failed exports, and so does a flush that does not complete. The
// Java agent's own exporters log inside the agent, to stderr, where the driver cannot count them.
//
// stdout gets one JSON line of facts the mock served, never message content.

package canitrace.driver;

import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.logs.SdkLoggerProvider;
import io.opentelemetry.sdk.metrics.SdkMeterProvider;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import java.util.logging.Handler;
import java.util.logging.Level;
import java.util.logging.LogRecord;
import java.util.logging.Logger;

public final class CanitraceSdkDriver {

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
    static final String BOOTSTRAP_ENV = "CANITRACE_BOOTSTRAP";
    static final String BOOTSTRAP_PACKAGE = "telemetry";
    static final long FLUSH_SECONDS = 10;
    static final List<String> EXPORT_FAILURES = Collections.synchronizedList(new ArrayList<>());
    private static final String OTEL_LOGGER = "io.opentelemetry";
    private static final String AGENT_CLASS = "io.opentelemetry.javaagent.OpenTelemetryAgent";
    /** Kept so that java.util.logging does not drop the logger and its handler. */
    private static final Logger OTEL_JUL = Logger.getLogger(OTEL_LOGGER);

    private CanitraceSdkDriver() {}

    /** The layer's telemetry is not set up as declared. */
    public static final class SetupError extends RuntimeException {
        public SetupError(String message) {
            super(message);
        }
    }

    /** Checks that a layer's set-up took effect; throws SetupError if not. */
    @FunctionalInterface
    public interface Layer {
        void check();
    }

    /** Runs one scenario against the mock; returns the exit code. */
    @FunctionalInterface
    public interface Scenario {
        int run(String model) throws Exception;
    }

    /**
     * The OpenTelemetry SDK the set-up class installed as the global OpenTelemetry: a tracer
     * provider that samples every trace, and tracer, meter and logger providers that export over
     * OTLP.
     */
    public static void pipeline() {
        SdkTracerProvider tracers = sdk("tracer", () -> GlobalOpenTelemetry.getTracerProvider(), SdkTracerProvider.class);
        String sampler = tracers.getSampler().getDescription();
        if (!sampler.contains("AlwaysOnSampler") && !sampler.contains("TraceIdRatioBased{1.000000}")) {
            throw new SetupError("the tracer provider does not sample every trace: " + sampler);
        }
        SdkMeterProvider meters = sdk("meter", () -> GlobalOpenTelemetry.getMeterProvider(), SdkMeterProvider.class);
        SdkLoggerProvider loggers = sdk("logger", () -> GlobalOpenTelemetry.get().getLogsBridge(), SdkLoggerProvider.class);
        for (Object provider : List.of(tracers, meters, loggers)) {
            if (!provider.toString().contains("Otlp")) {
                throw new SetupError("not exported over OTLP: " + provider);
            }
        }
    }

    private static <T> T sdk(String kind, Supplier<Object> global, Class<T> expected) {
        Object provider = unobfuscate(global.get());
        if (!expected.isInstance(provider)) {
            throw new SetupError(
                    "the OpenTelemetry SDK is not set up: the global " + kind + " provider is "
                            + provider.getClass().getName());
        }
        return expected.cast(provider);
    }

    /**
     * The SDK provider behind a global one: the SDK hands out its providers wrapped, so that
     * they cannot be cast to its classes, and unwraps them with a method of the wrapper's own,
     * `unobfuscate`. Anything else as is.
     */
    static Object unobfuscate(Object provider) {
        try {
            Method method = provider.getClass().getMethod("unobfuscate");
            method.setAccessible(true);
            return method.invoke(provider);
        } catch (NoSuchMethodException error) {
            return provider;
        } catch (ReflectiveOperationException | RuntimeException error) {
            throw new SetupError("cannot read the global OpenTelemetry provider: " + error);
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

    /** Errors and warnings of the SDK's exporters, as failures. */
    static void watchErrors() {
        OTEL_JUL.addHandler(
                new Handler() {
                    @Override
                    public void publish(LogRecord record) {
                        if (record.getLevel().intValue() >= Level.WARNING.intValue()
                                && record.getLoggerName().startsWith(OTEL_LOGGER + ".exporter")) {
                            EXPORT_FAILURES.add(record.getLoggerName() + ": " + record.getMessage());
                        }
                    }

                    @Override
                    public void flush() {}

                    @Override
                    public void close() {}
                });
    }

    /** Load the layer's set-up class, if it has one, as the application's first step. */
    static void loadBootstrap() {
        String name = System.getenv().getOrDefault(BOOTSTRAP_ENV, "");
        if (name.isEmpty()) {
            return;
        }
        try {
            Class.forName(BOOTSTRAP_PACKAGE + "." + name);
        } catch (ClassNotFoundException error) {
            throw new SetupError("no set-up class " + BOOTSTRAP_PACKAGE + "." + name);
        }
    }

    /**
     * Flush and shut down the SDK providers the global OpenTelemetry has (none under the Java
     * agent, which flushes its own at exit); false if one did not complete in time.
     */
    static boolean flush() {
        List<Supplier<CompletableResultCode>> steps = new ArrayList<>();
        if (unobfuscate(GlobalOpenTelemetry.getTracerProvider()) instanceof SdkTracerProvider p) {
            steps.add(p::forceFlush);
            steps.add(p::shutdown);
        }
        if (unobfuscate(GlobalOpenTelemetry.getMeterProvider()) instanceof SdkMeterProvider p) {
            steps.add(p::forceFlush);
            steps.add(p::shutdown);
        }
        if (unobfuscate(GlobalOpenTelemetry.get().getLogsBridge()) instanceof SdkLoggerProvider p) {
            steps.add(p::forceFlush);
            steps.add(p::shutdown);
        }
        boolean flushed = true;
        for (Supplier<CompletableResultCode> step : steps) {
            flushed &= step.get().join(FLUSH_SECONDS, TimeUnit.SECONDS).isSuccess();
        }
        return flushed;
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
     * Load the layer's set-up class, check the baked-in layer, run the scenario the runner asked
     * for, flush the pipeline. The exit code.
     */
    static int execute(Map<String, Layer> layers, Map<String, Scenario> scenarios) {
        String layer = System.getenv().getOrDefault("CANITRACE_LAYER", "");
        String scenario = System.getenv().getOrDefault("CANITRACE_SCENARIO", "");
        if (!layers.containsKey(layer) || !scenarios.containsKey(scenario)) {
            System.err.printf("unknown layer \"%s\" or scenario \"%s\"%n", layer, scenario);
            return 2;
        }
        watchErrors();
        int code;
        try {
            loadBootstrap();
            layers.get(layer).check();
            code = scenarios.get(scenario).run(System.getenv("CANITRACE_REQUEST_MODEL"));
        } catch (SetupError error) {
            System.err.println(error.getMessage());
            code = 3;
        } catch (Exception error) {
            error.printStackTrace();
            code = 1;
        }
        if (!flush()) {
            EXPORT_FAILURES.add("flush: a provider did not flush or shut down in time");
        }
        if (!EXPORT_FAILURES.isEmpty()) {
            System.err.println("telemetry not exported: " + EXPORT_FAILURES);
            return 3;
        }
        return code;
    }

    /** `execute`, then exit with its code. */
    public static void run(Map<String, Layer> layers, Map<String, Scenario> scenarios) {
        System.exit(execute(layers, scenarios));
    }
}
