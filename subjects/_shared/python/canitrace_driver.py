"""What every Python framework driver shares: the application's telemetry pipeline and its exit.

Copied into each Python subject image that uses it as the module ``canitrace_driver`` (see the
subject's Dockerfile and ADR-0013). A driver declares its layers and scenarios and hands them to
`main`, which runs one scenario and exits the way ADR-0013 describes:

- 0 when the scenario went as scripted, 1 for any other outcome of the scenario,
- 2 for an unknown scenario or layer,
- 3 when the layer's telemetry is not set up as declared, or could not be exported or flushed.

stdout gets one JSON line of facts the mock served, never message content.
"""

import json
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

try:  # The logs API and SDK left their private modules in OpenTelemetry Python 1.46.
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.logs import get_logger_provider, set_logger_provider
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
except ImportError:  # 1.45 and earlier
    from opentelemetry._logs import get_logger_provider, set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE_NAME = "canitrace-driver"
PROMPT = "Say hello."
FLUSH_MILLIS = 10_000
export_failures: list[str] = []


class SetupError(RuntimeError):
    """The layer's telemetry is not set up as declared."""


class Flushable(Protocol):
    def force_flush(self, timeout_millis: int = ...) -> bool: ...

    def shutdown(self) -> Any: ...


@dataclass
class Telemetry:
    """What a layer set up: the providers to flush and shut down at exit, in that order.

    ``drain`` runs first, after the scenario: it hands telemetry a framework still buffers
    (for example in a background thread) to the providers.
    """

    providers: Sequence[Flushable]
    drain: Callable[[], None] = field(default=lambda: None)


class _Checked:
    """Mixed into an exporter: records every export that does not succeed."""

    def export(self, *args: Any, **kwargs: Any) -> Any:
        result = super().export(*args, **kwargs)  # type: ignore[misc]
        if getattr(result, "name", "") != "SUCCESS":
            export_failures.append(f"{type(self).__name__}: {result}")
        return result


class SpanExporter(_Checked, OTLPSpanExporter):
    pass


class MetricExporter(_Checked, OTLPMetricExporter):
    pass


class LogExporter(_Checked, OTLPLogExporter):
    pass


def setup_sdk() -> Telemetry:
    """The OpenTelemetry SDK with OTLP/HTTP export of traces, metrics and logs, set globally.

    Its endpoint is OTEL_EXPORTER_OTLP_ENDPOINT, from the sandbox wiring.
    """
    resource = Resource.create({"service.name": SERVICE_NAME})
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(SpanExporter()))
    reader = PeriodicExportingMetricReader(MetricExporter())
    meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(LogExporter()))
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(meter_provider)
    set_logger_provider(logger_provider)
    return Telemetry((tracer_provider, meter_provider, logger_provider))


def installed_sdk() -> Telemetry:
    """The global providers someone else installed (opentelemetry-instrument), checked to be SDK.

    Their exporters are not the driver's, so call `watch_errors` to see failed exports.
    """
    providers = (trace.get_tracer_provider(), metrics.get_meter_provider(), get_logger_provider())
    if not (
        isinstance(providers[0], TracerProvider)
        and isinstance(providers[1], MeterProvider)
        and isinstance(providers[2], LoggerProvider)
    ):
        raise SetupError(f"the OpenTelemetry SDK is not installed: {providers}")
    return Telemetry(providers)


def zero_code_bundle() -> Telemetry:
    """L3-auto: the SDK opentelemetry-instrument set up, whatever the bundle instruments.

    The bundle's choice of instrumentations is what L3-auto measures (ADR-0019), so the driver
    requires none of them; it checks only that the distro installed SDK providers.
    """
    watch_errors()
    return installed_sdk()


class _ErrorLog(logging.Handler):
    """Records every error a logger reports, such as a failed export."""

    def emit(self, record: logging.LogRecord) -> None:
        export_failures.append(f"{record.name}: {record.getMessage()}")


def watch_errors(*loggers: str) -> None:
    """Count errors these loggers report as failed exports.

    For pipelines whose exporters the driver did not build (zero-code, a vendor SDK), and for
    frameworks that drop telemetry with only a log line.
    """
    for name in ("opentelemetry", *loggers):
        logging.getLogger(name).addHandler(_ErrorLog(logging.ERROR))


def report(**facts: object) -> None:
    print(json.dumps(facts, sort_keys=True), flush=True)


def _shutdown(telemetry: Telemetry) -> bool:
    """Drain, flush and shut down every provider; False if anything was not exported."""
    try:
        telemetry.drain()
    except Exception as error:  # any failure to drain is a failed export
        export_failures.append(f"drain: {error!r}")
    flushed = all([p.force_flush(FLUSH_MILLIS) for p in telemetry.providers])
    for provider in telemetry.providers:
        provider.shutdown()
    return flushed and not export_failures


def main(
    layers: Mapping[str, Callable[[], Telemetry]], scenarios: Mapping[str, Callable[[str], int]]
) -> int:
    """Set up the baked-in layer, run the scenario the runner asked for, flush, exit."""
    layer = os.environ.get("CANITRACE_LAYER", "")
    scenario = os.environ.get("CANITRACE_SCENARIO", "")
    if layer not in layers or scenario not in scenarios:
        print(f"unknown layer {layer!r} or scenario {scenario!r}", file=sys.stderr)
        return 2
    try:
        telemetry = layers[layer]()
    except SetupError as error:
        print(error, file=sys.stderr)
        return 3
    try:
        code = scenarios[scenario](os.environ["CANITRACE_REQUEST_MODEL"])
    finally:
        exported = _shutdown(telemetry)
    if not exported:
        print(f"telemetry not exported: {export_failures}", file=sys.stderr)
        return 3
    return code
