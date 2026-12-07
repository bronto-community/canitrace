"""Driver for openai-python: runs one canitrace scenario against the mock (ADR-0013).

The sandbox wiring comes from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock),
OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL
(what to do) and CANITRACE_LAYER (baked into the image). Every layer sets up the OpenTelemetry
SDK the same way, as an application would; only L3 adds the instrumentation.

Exit codes: 0 when the scenario went as scripted (for chat.error: the SDK raised RateLimitError),
1 for any other outcome, 2 for an unknown scenario or layer, 3 when telemetry could not be
exported or flushed. stdout gets one JSON line of facts the mock served, never message content.
"""

import json
import os
import sys
from collections.abc import Callable
from typing import Any

import openai
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE_NAME = "canitrace-driver"
MESSAGES: list[Any] = [{"role": "user", "content": "Say hello."}]
FLUSH_MILLIS = 10_000
export_failures: list[str] = []


class _Checked:
    """Mixed into an exporter: records every export that does not succeed."""

    def export(self, *args: Any, **kwargs: Any) -> Any:
        result = super().export(*args, **kwargs)
        if getattr(result, "name", "") != "SUCCESS":
            export_failures.append(f"{type(self).__name__}: {result}")
        return result


class SpanExporter(_Checked, OTLPSpanExporter):
    pass


class MetricExporter(_Checked, OTLPMetricExporter):
    pass


class LogExporter(_Checked, OTLPLogExporter):
    pass


def setup_telemetry() -> tuple[TracerProvider, MeterProvider, LoggerProvider]:
    """The OpenTelemetry SDK with OTLP/HTTP export of traces, metrics and logs."""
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
    return tracer_provider, meter_provider, logger_provider


def instrument_l3() -> None:
    from opentelemetry.instrumentation.openai_v2 import OpenAIInstrumentor

    OpenAIInstrumentor().instrument()


LAYERS: dict[str, Callable[[], None]] = {"L0": lambda: None, "L3": instrument_l3}


def report(**facts: object) -> None:
    print(json.dumps(facts, sort_keys=True), flush=True)


def chat(client: openai.OpenAI, model: str) -> int:
    completion = client.chat.completions.create(model=model, messages=MESSAGES)
    usage = completion.usage
    report(
        outcome="completed",
        id=completion.id,
        model=completion.model,
        finish_reasons=[c.finish_reason for c in completion.choices],
        prompt_tokens=usage.prompt_tokens if usage else None,
        completion_tokens=usage.completion_tokens if usage else None,
    )
    return 0


def chat_rate_limited(client: openai.OpenAI, model: str) -> int:
    try:
        client.chat.completions.create(model=model, messages=MESSAGES)
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


SCENARIOS: dict[str, Callable[[openai.OpenAI, str], int]] = {
    "chat.basic": chat,
    "chat.cached": chat,
    "chat.error": chat_rate_limited,
}


def shutdown(providers: tuple[TracerProvider, MeterProvider, LoggerProvider]) -> bool:
    """Flush and shut down every provider; False if anything was not exported."""
    flushed = all(p.force_flush(FLUSH_MILLIS) for p in providers)
    for provider in providers:
        provider.shutdown()
    return flushed and not export_failures


def main() -> int:
    layer = os.environ.get("CANITRACE_LAYER", "")
    scenario = os.environ.get("CANITRACE_SCENARIO", "")
    if layer not in LAYERS or scenario not in SCENARIOS:
        print(f"unknown layer {layer!r} or scenario {scenario!r}", file=sys.stderr)
        return 2
    providers = setup_telemetry()
    LAYERS[layer]()
    try:
        # One call per model call in the scenario: no retries (a 429 stays one request).
        client = openai.OpenAI(max_retries=0, timeout=30)
        code = SCENARIOS[scenario](client, os.environ["CANITRACE_REQUEST_MODEL"])
    finally:
        exported = shutdown(providers)
    if not exported:
        print(f"telemetry not exported: {export_failures}", file=sys.stderr)
        return 3
    return code


if __name__ == "__main__":
    sys.exit(main())
