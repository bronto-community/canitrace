package telemetry;

import io.opentelemetry.sdk.OpenTelemetrySdk;
import io.opentelemetry.sdk.autoconfigure.AutoConfiguredOpenTelemetrySdk;
import java.util.Map;

/**
 * OpenTelemetry for this application: traces, metrics and logs, exported over OTLP/HTTP.
 *
 * <p>Load it first in your main method, before anything else: {@code
 * Class.forName("telemetry.Telemetry")}. The OpenTelemetry SDK's autoconfigure module reads its
 * settings from the OTEL_* environment variables: OTEL_EXPORTER_OTLP_ENDPOINT says where to send,
 * OTEL_SERVICE_NAME names the service. The protocol defaults to http/protobuf here (the module's
 * own default is grpc); OTEL_EXPORTER_OTLP_PROTOCOL overrides it. The SDK becomes the global
 * OpenTelemetry, which instrumentation libraries use, and flushes when the application exits.
 */
public final class Telemetry {

    public static final OpenTelemetrySdk SDK =
            AutoConfiguredOpenTelemetrySdk.builder()
                    .addPropertiesSupplier(() -> Map.of("otel.exporter.otlp.protocol", "http/protobuf"))
                    .setResultAsGlobal()
                    .build()
                    .getOpenTelemetrySdk();

    private Telemetry() {}
}
