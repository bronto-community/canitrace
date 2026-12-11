"""Driver for openai-python: runs one canitrace scenario against the mock (ADR-0013).

The sandbox wiring comes from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock),
OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL
(what to do) and CANITRACE_LAYER (baked into the image). The bootstrap, the pipeline check, the
exit codes and the flush at exit are shared with the other Python drivers (``canitrace_driver``,
from subjects/_shared/python).

Each layer's set-up is declared in subject.toml (ADR-0029); the driver only checks it took effect.

- L0 and L1 import the application's telemetry set-up first (subjects/_shared/python/
  telemetry.py): the OpenTelemetry SDK with OTLP export. L1 differs from L0 only by its
  configuration (OPENAI_LOG=debug).
- L3 starts under opentelemetry-instrument, the instrumentation's documented zero-code path:
  opentelemetry-distro sets up the same SDK (OTLP/HTTP, from the layer's configuration) and the
  instrumentation before this module runs. The driver checks the SDK and the instrumentation.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), started the same
  way; the driver checks only the SDK, since which instrumentations the bundle brings is what is
  measured.

stdout gets one JSON line of facts the mock served, never message content.
"""

import sys
from typing import Any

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

MESSAGES: list[Any] = [{"role": "user", "content": PROMPT}]


def zero_code() -> Telemetry:
    """L3: the SDK and the instrumentation opentelemetry-instrument set up, checked."""
    from opentelemetry.instrumentation.genai.openai import OpenAIInstrumentor

    telemetry = pipeline()
    if not OpenAIInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument openai")
    return telemetry


def client() -> openai.OpenAI:
    # One call per model call in the scenario: no retries (a 429 stays one request).
    return openai.OpenAI(max_retries=0, timeout=30)


def chat(model: str) -> int:
    completion = client().chat.completions.create(model=model, messages=MESSAGES)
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


def chat_rate_limited(model: str) -> int:
    try:
        client().chat.completions.create(model=model, messages=MESSAGES)
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


LAYERS = {"L0": pipeline, "L1": pipeline, "L3": zero_code, "L3-auto": zero_code_bundle}
SCENARIOS = {"chat.basic": chat, "chat.cached": chat, "chat.error": chat_rate_limited}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
