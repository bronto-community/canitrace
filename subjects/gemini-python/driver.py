"""Driver for gemini-python: runs one canitrace scenario against the mock (ADR-0013, ADR-0023).

One non-streamed ``client.models.generate_content`` per scenario on a Gemini Developer API client
from the Google GenAI SDK, with one attempt (``HttpRetryOptions(attempts=1)``; the SDK's default is
also not to retry), so a 429 stays one request. The sandbox wiring comes from the environment, read
by the SDK itself: GOOGLE_GEMINI_BASE_URL (the mock) and GEMINI_API_KEY (a dummy);
OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to
do) and CANITRACE_LAYER (baked into the image). The bootstrap, the pipeline check, the exit codes
and the flush at exit are shared with the other Python drivers (``canitrace_driver``, from
subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. The Google GenAI
  SDK emits nothing through it; L0 measures that.
- L3 is started under opentelemetry-instrument, its declared start command, the instrumentation's
  zero-code path. The driver checks the SDK is in place and that the instrumentation either
  instruments the Google GenAI SDK or declines it for the reason it declares: the installed SDK is
  outside the versions it supports (ADR-0023). That is what anyone installing the instrumentation
  today gets, so it is measured; any other reason is a set-up error.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle brings
  is what is measured.
"""

import sys

from canitrace_driver import (
    PROMPT,
    SetupError,
    Telemetry,
    main,
    pipeline,
    report,
    zero_code_bundle,
)
from google import genai
from google.genai import errors, types

MAX_TOKENS = 64
INSTRUMENTATION = "opentelemetry-instrumentation-google-genai"


def native() -> Telemetry:
    """L0: the application's SDK; the Google GenAI SDK has no telemetry setting to leave at its
    default."""
    return pipeline()


def zero_code() -> Telemetry:
    """L3: the SDK opentelemetry-instrument set up, and the instrumentation in place or declined
    for the version range it declares."""
    from importlib.metadata import distribution

    from opentelemetry.instrumentation.dependencies import get_dist_dependency_conflicts
    from opentelemetry.instrumentation.google_genai import GoogleGenAiSdkInstrumentor

    telemetry = pipeline()
    if GoogleGenAiSdkInstrumentor().is_instrumented_by_opentelemetry:
        return telemetry
    conflict = get_dist_dependency_conflicts(distribution(INSTRUMENTATION))
    if conflict is None or "google-genai" not in str(conflict):
        raise SetupError("zero-code did not instrument google-genai")
    print(f"{INSTRUMENTATION} is installed and declines this google-genai", file=sys.stderr)
    return telemetry


def client() -> genai.Client:
    options = types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1), timeout=30_000)
    return genai.Client(http_options=options)


def generate(name: str) -> types.GenerateContentResponse:
    gemini = client()
    try:
        return gemini.models.generate_content(
            model=name,
            contents=PROMPT,
            config=types.GenerateContentConfig(max_output_tokens=MAX_TOKENS),
        )
    finally:
        gemini.close()


def chat(name: str) -> int:
    response = generate(name)
    usage = response.usage_metadata
    candidate = (response.candidates or [None])[0]
    finish = candidate.finish_reason if candidate is not None else None
    report(
        outcome="completed",
        id=response.response_id,
        model=response.model_version,
        finish_reason=finish.value if finish is not None else None,
        prompt_tokens=usage.prompt_token_count if usage else None,
        cached_content_tokens=usage.cached_content_token_count if usage else None,
        candidates_tokens=usage.candidates_token_count if usage else None,
    )
    return 0


def chat_exhausted(name: str) -> int:
    try:
        generate(name)
    except errors.ClientError as error:
        report(outcome="rate_limited", status=error.code, code=error.status)
        return 0 if (error.code, error.status) == (429, "RESOURCE_EXHAUSTED") else 1
    report(outcome="unexpected_success")
    return 1


LAYERS = {"L0": native, "L3": zero_code, "L3-auto": zero_code_bundle}
SCENARIOS = {"chat.basic": chat, "chat.cached": chat, "chat.error": chat_exhausted}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
