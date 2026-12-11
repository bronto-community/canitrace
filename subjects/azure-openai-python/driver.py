"""Driver for azure-openai-python: runs one canitrace scenario against the mock (ADR-0025).

One non-streamed ``client.chat.completions.create`` per scenario on the OpenAI SDK's ``OpenAI``
client pointed at an Azure OpenAI resource's v1 endpoint, the way Microsoft's documentation and the
SDK's README set it up for Azure: ``base_url`` is the resource endpoint plus ``/openai/v1/``,
``api_key`` the resource key, ``model`` the deployment name. Retries are off (``max_retries=0``), so
a 429 stays one request. The sandbox wiring comes from the environment: AZURE_OPENAI_ENDPOINT (the
mock, under an Azure-shaped host name) and AZURE_OPENAI_API_KEY (a dummy), read here as Microsoft's
samples read them; OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and
CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the image). The bootstrap, the
pipeline check, the exit codes and the flush at exit are shared with the other Python drivers
(``canitrace_driver``, from subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. The OpenAI SDK
  emits nothing through it; L0 measures that. L1 differs only by its configuration
  (OPENAI_LOG=debug).
- L3 is started under opentelemetry-instrument, its declared start command, the instrumentation's
  zero-code path. The driver checks the SDK is in place and the OpenAI instrumentation is active.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle brings
  is what is measured.
"""

import os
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
    """L3: the SDK and the OpenAI instrumentation opentelemetry-instrument set up, checked."""
    from opentelemetry.instrumentation.genai.openai import OpenAIInstrumentor

    telemetry = pipeline()
    if not OpenAIInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument openai")
    return telemetry


def client() -> openai.OpenAI:
    endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
    return openai.OpenAI(
        base_url=f"{endpoint}/openai/v1/",
        api_key=os.environ["AZURE_OPENAI_API_KEY"],
        max_retries=0,
        timeout=30,
    )


def chat(deployment: str) -> int:
    with client() as azure:
        completion = azure.chat.completions.create(model=deployment, messages=MESSAGES)
    usage = completion.usage
    details = usage.prompt_tokens_details if usage else None
    report(
        outcome="completed",
        id=completion.id,
        model=completion.model,
        finish_reasons=[c.finish_reason for c in completion.choices],
        prompt_tokens=usage.prompt_tokens if usage else None,
        cached_tokens=details.cached_tokens if details else None,
        completion_tokens=usage.completion_tokens if usage else None,
    )
    return 0


def chat_rate_limited(deployment: str) -> int:
    try:
        with client() as azure:
            azure.chat.completions.create(model=deployment, messages=MESSAGES)
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


LAYERS = {"L0": pipeline, "L1": pipeline, "L3": zero_code, "L3-auto": zero_code_bundle}
SCENARIOS = {"chat.basic": chat, "chat.cached": chat, "chat.error": chat_rate_limited}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
