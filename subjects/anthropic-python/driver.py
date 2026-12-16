"""Driver for anthropic-python: runs one canitrace scenario against the mock (ADR-0013, ADR-0018).

One non-streamed ``client.messages.create`` per model call, with ``max_retries=0`` so a 429 stays
one request. The sandbox wiring comes from the environment: ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY
(the mock, read by the SDK), OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and
CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER (baked into the image). The bootstrap, the
pipeline check, the exit codes and the flush at exit are shared with the other Python drivers
(``canitrace_driver``, from subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. The SDK's own
  tracing is on by default and uses the global tracer provider, so the driver checks only that
  nothing turned it off.
- L1 is L0 with the SDK's options at maximum, through the layer's configuration: message content in
  its spans and debug logging. The driver checks both took effect.
- L3 is started under opentelemetry-instrument, its declared start command, the instrumentation's
  documented zero-code path, with the SDK's tracing turned off as the instrumentation's
  documentation says. The driver checks the SDK, the instrumentation and that setting are in place.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument, with nothing turned off: the SDK's own tracing stays on. The driver
  checks only the SDK: which instrumentations the bundle brings is what is measured.
"""

import logging
import os
import sys

import anthropic
from anthropic import beta_tool
from canitrace_driver import (
    AGENT_PROMPT,
    CITY_SCHEMA,
    PROMPT,
    TOOL_PROMPT,
    WEATHER_DESCRIPTION,
    SetupError,
    Telemetry,
    get_time,
    get_weather,
    main,
    pipeline,
    report,
    run_tool,
    zero_code_bundle,
)

MAX_TOKENS = 64


def native() -> Telemetry:
    """L0: the application's SDK; the Anthropic SDK's own tracing left at its default (on)."""
    if os.environ.get("ANTHROPIC_OPEN_TELEMETRY", "").lower() == "false":
        raise SetupError("the SDK's tracing is turned off")
    return pipeline()


def native_maximum() -> Telemetry:
    """L1: L0 with message content in the SDK's spans and its debug logging on."""
    telemetry = native()
    if os.environ.get("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "").lower() != "content":
        raise SetupError("the SDK's tracing does not record content")
    if not logging.getLogger("anthropic").isEnabledFor(logging.DEBUG):
        raise SetupError("the SDK's debug logging is not on")
    return telemetry


def zero_code() -> Telemetry:
    """L3: the SDK and instrumentation opentelemetry-instrument set up, checked to be in place."""
    from opentelemetry.instrumentation.genai.anthropic import AnthropicInstrumentor

    telemetry = pipeline()
    if not AnthropicInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument anthropic")
    if os.environ.get("ANTHROPIC_OPEN_TELEMETRY", "").lower() != "false":
        raise SetupError("the SDK's own tracing would duplicate the instrumentation's spans")
    return telemetry


def client() -> anthropic.Anthropic:
    return anthropic.Anthropic(max_retries=0, timeout=30)


def create(name: str) -> anthropic.types.Message:
    return client().messages.create(
        model=name, max_tokens=MAX_TOKENS, messages=[{"role": "user", "content": PROMPT}]
    )


def chat(name: str) -> int:
    message = create(name)
    report(
        outcome="completed",
        id=message.id,
        model=message.model,
        stop_reason=message.stop_reason,
        input_tokens=message.usage.input_tokens,
        cache_read_input_tokens=message.usage.cache_read_input_tokens,
        output_tokens=message.usage.output_tokens,
    )
    return 0


def chat_rate_limited(name: str) -> int:
    try:
        create(name)
    except anthropic.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, type=error.type)
        return 0
    report(outcome="unexpected_success")
    return 1


def tool_call(name: str) -> int:
    """tool.call: one tool round trip, the application running the tool, as the SDK's tool use
    guide shows it: the tools on every request, the reply's ``tool_use`` blocks answered with
    ``tool_result`` blocks in the next user message."""
    anthropic_client = client()
    tools: list[anthropic.types.ToolParam] = [
        {"name": "get_weather", "description": WEATHER_DESCRIPTION, "input_schema": CITY_SCHEMA}
    ]
    messages: list[anthropic.types.MessageParam] = [{"role": "user", "content": TOOL_PROMPT}]
    first = anthropic_client.messages.create(
        model=name, max_tokens=MAX_TOKENS, tools=tools, messages=messages
    )
    results: list[anthropic.types.ToolResultBlockParam] = [
        {
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": run_tool(block.name, block.input),
        }  # type: ignore[arg-type]
        for block in first.content
        if block.type == "tool_use"
    ]
    messages += [
        {"role": "assistant", "content": first.content},
        {"role": "user", "content": results},
    ]
    second = anthropic_client.messages.create(
        model=name, max_tokens=MAX_TOKENS, tools=tools, messages=messages
    )
    stop_reasons = [first.stop_reason, second.stop_reason]
    report(
        outcome="completed",
        ids=[first.id, second.id],
        stop_reasons=stop_reasons,
        tool_results=len(results),
    )
    return 0 if stop_reasons == ["tool_use", "end_turn"] and len(results) == 1 else 1


def agent_loop(name: str) -> int:
    """agent.loop: the SDK's tool runner runs both tools until the model answers. It is the
    documented way to let the SDK run tools, and sits under ``client.beta`` (anthropic 2.18.0,
    ``beta.messages.tool_runner``; https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-runner).
    The SDK has no agent, so no agent name is set anywhere."""
    runner = client().beta.messages.tool_runner(
        model=name,
        max_tokens=MAX_TOKENS,
        tools=[beta_tool(get_weather), beta_tool(get_time)],
        messages=[{"role": "user", "content": AGENT_PROMPT}],
    )
    replies = list(runner)
    stop_reasons = [message.stop_reason for message in replies]
    report(outcome="completed", ids=[m.id for m in replies], stop_reasons=stop_reasons)
    return 0 if stop_reasons == ["tool_use", "tool_use", "end_turn"] else 1


LAYERS = {
    "L0": native,
    "L1": native_maximum,
    "L3": zero_code,
    "L3-auto": zero_code_bundle,
}
SCENARIOS = {
    "agent.loop": agent_loop,
    "chat.basic": chat,
    "chat.cached": chat,
    "chat.error": chat_rate_limited,
    "tool.call": tool_call,
}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
