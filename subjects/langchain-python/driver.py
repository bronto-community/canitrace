"""Driver for langchain-python: runs one canitrace scenario against the mock (ADR-0013).

One non-streamed ``ChatOpenAI.invoke`` per scenario, with ``max_retries=0`` so a 429 stays one
request. The sandbox wiring comes from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the
mock), OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL
(what to do) and CANITRACE_LAYER (baked into the image). The pipeline, the exit codes and the flush
at exit are shared with the other Python framework drivers (``canitrace_driver``, from
subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. Nothing else.
- L1 turns on LangChain's own tracing (LangSmith) in OpenTelemetry-only mode, through the layer's
  configuration. LangSmith picks up the global tracer provider L0's set-up installs. Its runs are
  handed to OpenTelemetry by a background thread, so the driver waits for it before flushing; errors
  LangSmith logs while exporting count as failed exports.
- L3 is started under opentelemetry-instrument, its declared start command, the instrumentation's
  documented zero-code path. The driver only checks that the SDK and the instrumentation are in
  place.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle brings
  is what is measured.
"""

import os
import sys

import openai
from canitrace_driver import (
    PROMPT,
    SetupError,
    Telemetry,
    main,
    pipeline,
    report,
    zero_code_bundle,
)
from langchain_openai import ChatOpenAI


def langsmith_otel() -> Telemetry:
    """L0's SDK, with LangSmith's OpenTelemetry export checked to be on and to use it."""
    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langsmith import utils
    from langsmith.run_trees import get_cached_client

    telemetry = pipeline("langsmith")
    if not utils.tracing_is_enabled():
        raise SetupError("LangSmith tracing is not enabled")
    client = get_cached_client()
    if client.otel_exporter is None:
        raise SetupError("LangSmith did not set up its OpenTelemetry exporter")
    if not (utils.is_truish(os.environ.get("LANGSMITH_OTEL_ONLY"))):
        raise SetupError("LangSmith would also send runs to LangSmith")
    return Telemetry(telemetry.providers, drain=wait_for_all_tracers)


def zero_code() -> Telemetry:
    """The SDK and instrumentation opentelemetry-instrument set up, checked to be in place."""
    from opentelemetry.instrumentation.genai.langchain import LangChainInstrumentor

    telemetry = pipeline()
    if not LangChainInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument langchain")
    return telemetry


def model(name: str) -> ChatOpenAI:
    return ChatOpenAI(model=name, base_url=os.environ["OPENAI_BASE_URL"], max_retries=0, timeout=30)


def chat(name: str) -> int:
    message = model(name).invoke([("user", PROMPT)])
    usage = message.usage_metadata or {}
    report(
        outcome="completed",
        id=message.response_metadata.get("id"),
        model=message.response_metadata.get("model_name"),
        finish_reason=message.response_metadata.get("finish_reason"),
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
    )
    return 0


def chat_rate_limited(name: str) -> int:
    try:
        model(name).invoke([("user", PROMPT)])
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


LAYERS = {
    "L0": pipeline,
    "L1": langsmith_otel,
    "L3": zero_code,
    "L3-auto": zero_code_bundle,
}
SCENARIOS = {"chat.basic": chat, "chat.cached": chat, "chat.error": chat_rate_limited}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
