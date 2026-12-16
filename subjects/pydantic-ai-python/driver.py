"""Driver for pydantic-ai-python: runs one canitrace scenario against the mock (ADR-0013).

One ``Agent.run_sync`` per scenario with an ``OpenAIChatModel``, whose ``max_retries=0`` model
setting turns off the OpenAI client's retries so a 429 stays one request. The sandbox wiring comes
from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock), OTEL_EXPORTER_OTLP_ENDPOINT
(the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER
(baked into the image). The bootstrap, the pipeline check, the exit codes and the flush at exit
are shared with the other Python drivers (``canitrace_driver``, from subjects/_shared/python).
Each layer's set-up is declared in subject.toml (ADR-0029); the driver only checks it took effect.

- L0 imports the application's telemetry set-up first (L0/telemetry.py, ADR-0029): the
  OpenTelemetry SDK with OTLP export, as an application starts it. Nothing else.
- L1's set-up (L1/telemetry.py) also turns on Pydantic AI's built-in instrumentation for every
  agent, ``Agent.instrument_all(InstrumentationSettings(...))`` on L0's providers, default
  settings. The driver checks that agents are instrumented.
- L2's set-up (L2/telemetry.py) is Pydantic Logfire, the vendor's OpenTelemetry-based SDK:
  ``logfire.configure()`` with the layer's configuration (no sending to Logfire, OTLP to the
  sandbox's collector through the standard OTEL_EXPORTER_OTLP_ENDPOINT) and
  ``logfire.instrument_pydantic_ai()``. Logfire builds the SDK and its exporters; the driver
  checks it does not send to Logfire and instruments Pydantic AI, flushes through Logfire and
  sees failed exports through the errors it logs.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), started under
  opentelemetry-instrument, its declared start command. The driver checks only the SDK: which
  instrumentations the bundle brings is what is measured.
"""

import os
import sys
from collections.abc import Callable, Sequence

from canitrace_driver import (
    AGENT_NAME,
    AGENT_PROMPT,
    PROMPT,
    TOOL_PROMPT,
    SetupError,
    Telemetry,
    get_time,
    get_weather,
    main,
    pipeline,
    report,
    watch_errors,
    zero_code_bundle,
)
from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings


def _instrumented() -> bool:
    """Whether agents get instrumentation by default. Private, the only place it is kept."""
    return isinstance(Agent._instrument_default, InstrumentationSettings)


def native() -> Telemetry:
    """L1: L0's SDK and Pydantic AI's own instrumentation on every agent, checked."""
    telemetry = pipeline()
    if not _instrumented():
        raise SetupError("Pydantic AI instrumentation is not on")
    return telemetry


class _Logfire:
    """Logfire's own flush and shutdown, which cover every provider it set up."""

    def __init__(self, logfire: object) -> None:
        self._logfire = logfire

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._logfire.force_flush(timeout_millis)  # type: ignore[attr-defined]

    def shutdown(self) -> None:
        self._logfire.shutdown()  # type: ignore[attr-defined]


def logfire_sdk() -> Telemetry:
    """L2: Logfire, configured to export only to OTEL_EXPORTER_OTLP_ENDPOINT, and its
    integration, checked."""
    import logfire

    watch_errors("logfire")
    if logfire.DEFAULT_LOGFIRE_INSTANCE.config.send_to_logfire is not False:
        raise SetupError("Logfire would send to Logfire")
    if not _instrumented():
        raise SetupError("Logfire did not instrument Pydantic AI")
    return Telemetry((_Logfire(logfire),))


def agent(
    name: str, tools: Sequence[Callable[[str], str]] = (), agent_name: str | None = None
) -> Agent:
    provider = OpenAIProvider(
        base_url=os.environ["OPENAI_BASE_URL"], api_key=os.environ["OPENAI_API_KEY"]
    )
    settings = ModelSettings(max_retries=0, timeout=30)
    model = OpenAIChatModel(name, provider=provider, settings=settings)
    return Agent(model, name=agent_name, tools=tools)


def chat(name: str) -> int:
    result = agent(name).run_sync(PROMPT)
    response = result.response
    report(
        outcome="completed",
        id=response.provider_response_id,
        model=response.model_name,
        finish_reason=response.finish_reason,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )
    return 0


def chat_rate_limited(name: str) -> int:
    try:
        agent(name).run_sync(PROMPT)
    except ModelHTTPError as error:
        if error.status_code != 429:
            raise
        report(outcome="rate_limited", status=error.status_code, error=type(error).__name__)
        return 0
    report(outcome="unexpected_success")
    return 1


def finish_reasons(result: AgentRunResult[str]) -> list[str | None]:
    return [m.finish_reason for m in result.all_messages() if isinstance(m, ModelResponse)]


def tool_call(name: str) -> int:
    """tool.call: one tool round trip through Pydantic AI's normal tool API, a function tool
    on the agent: the agent sends the tool on every request, runs it and calls the model again."""
    result = agent(name, tools=[get_weather]).run_sync(TOOL_PROMPT)
    reasons = finish_reasons(result)
    report(outcome="completed", finish_reasons=reasons)
    return 0 if reasons == ["tool_call", "stop"] else 1


def agent_loop(name: str) -> int:
    """agent.loop: a Pydantic AI agent named weather_agent with both tools, run once."""
    result = agent(name, tools=[get_weather, get_time], agent_name=AGENT_NAME).run_sync(
        AGENT_PROMPT
    )
    reasons = finish_reasons(result)
    report(outcome="completed", finish_reasons=reasons)
    return 0 if reasons == ["tool_call", "tool_call", "stop"] else 1


LAYERS = {"L0": pipeline, "L1": native, "L2": logfire_sdk, "L3-auto": zero_code_bundle}
SCENARIOS = {
    "agent.loop": agent_loop,
    "chat.basic": chat,
    "chat.cached": chat,
    "chat.error": chat_rate_limited,
    "tool.call": tool_call,
}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
