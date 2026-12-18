"""Driver for openai-agents-python: runs one canitrace scenario against the mock (ADR-0013).

One ``Runner.run_sync`` per scenario with an ``Agent`` whose model is an
``OpenAIChatCompletionsModel``: the OpenAI Agents SDK calls the Responses API by default, and the
mock speaks Chat Completions only (ADR-0011), so the driver selects the Chat Completions model
class the SDK offers for it (``set_default_openai_api("chat_completions")`` is the same switch).
The client is built here, with ``max_retries=0`` so a 429 stays one request, and its base URL is
the mock's (OPENAI_BASE_URL). It is the client the SDK's model calls go through; it is not used
for the SDK's own tracing, which has its exporter turned off in the layers (see below). The
sandbox wiring comes from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock),
OTEL_EXPORTER_OTLP_ENDPOINT (the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what
to do) and CANITRACE_LAYER (baked into the image). The pipeline, the exit codes and the flush at
exit are shared with the other Python framework drivers (``canitrace_driver``, from
subjects/_shared/python).

The tool scenarios (ADR-0033) use the SDK's own tool API: ``function_tool`` over the shared
functions. ``agent.loop`` is an ``Agent`` named weather_agent with both tools, run by the
``Runner``, which loops until the model answers (``agent_entrypoint`` is ``agent``).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export. The SDK's own tracing (processors that export
  to OpenAI's tracing backend) is switched off in the layer's configuration, so nothing leaves the
  sandbox; it has no OpenTelemetry output.
- L3 is started under opentelemetry-instrument, its declared start command, which loads the
  OpenTelemetry project's OpenAI Agents and OpenAI instrumentations. The SDK's tracing stays on
  (the agents instrumentation hooks into it) with its OpenAI exporter removed through the
  instrumentation's own setting. The driver checks the SDK and both instrumentations.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle
  brings is what is measured.
"""

import os
import sys
from typing import Any

import openai
from agents import (
    Agent,
    OpenAIChatCompletionsModel,
    Runner,
    RunResult,
    function_tool,
    set_default_openai_client,
    set_tracing_disabled,
)
from agents.items import ToolCallItem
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
    zero_code_bundle,
)

INSTRUCTIONS = "You are a helpful assistant."


def zero_code() -> Telemetry:
    """L3: the SDK and both instrumentations opentelemetry-instrument set up, checked."""
    from opentelemetry.instrumentation.genai.openai import OpenAIInstrumentor
    from opentelemetry.instrumentation.genai.openai_agents import OpenAIAgentsInstrumentor

    telemetry = pipeline()
    if not OpenAIAgentsInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument openai-agents")
    if not OpenAIInstrumentor().is_instrumented_by_opentelemetry:
        raise SetupError("zero-code did not instrument openai")
    return telemetry


def bundle() -> Telemetry:
    """L3-auto: the zero-code bundle's SDK, with the Agents SDK's own tracing, whose default
    exporter sends traces to OpenAI, switched off here: the layer's configuration is the bundle's
    OTLP wiring only (ADR-0019). The bundle has nothing for the Agents SDK to hook into."""
    telemetry = zero_code_bundle()
    set_tracing_disabled(True)
    return telemetry


def client() -> openai.AsyncOpenAI:
    # One call per model call in the scenario: no retries (a 429 stays one request). The base URL
    # and key come from OPENAI_BASE_URL and OPENAI_API_KEY, set explicitly so the mock is the
    # only server the SDK can reach.
    return openai.AsyncOpenAI(
        base_url=os.environ["OPENAI_BASE_URL"],
        api_key=os.environ["OPENAI_API_KEY"],
        max_retries=0,
        timeout=30,
    )


def agent(model: str, tools: list[Any], name: str = "assistant") -> Agent[Any]:
    openai_client = client()
    # Nothing in the application reaches the OpenAI API, tracing included.
    set_default_openai_client(openai_client, use_for_tracing=False)
    return Agent(
        name=name,
        instructions=INSTRUCTIONS,
        model=OpenAIChatCompletionsModel(model=model, openai_client=openai_client),
        tools=tools,
    )


def run(model: str, prompt: str, tools: list[Any], name: str = "assistant") -> RunResult:
    return Runner.run_sync(agent(model, tools, name), prompt)


def chat(model: str) -> int:
    result = run(model, PROMPT, [])
    usage = result.context_wrapper.usage
    report(
        outcome="completed",
        requests=usage.requests,
        input_tokens=usage.input_tokens,
        cached_tokens=usage.input_tokens_details.cached_tokens,
        output_tokens=usage.output_tokens,
        output=bool(result.final_output),
    )
    return 0 if usage.requests == 1 else 1


def chat_rate_limited(model: str) -> int:
    try:
        run(model, PROMPT, [])
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


def run_tools(model: str, tools: list[Any], prompt: str, name: str) -> int:
    result = run(model, prompt, tools, name)
    called = [i.raw_item.name for i in result.new_items if isinstance(i, ToolCallItem)]
    requests = result.context_wrapper.usage.requests
    report(outcome="completed", requests=requests, tools_called=called)
    expected = [t.name for t in tools]
    return 0 if called == expected and requests == len(tools) + 1 else 1


def tool_call(model: str) -> int:
    """tool.call: one tool round trip: the model asks for get_weather, the SDK runs it, the model
    answers."""
    return run_tools(model, [function_tool(get_weather)], TOOL_PROMPT, "assistant")


def agent_loop(model: str) -> int:
    """agent.loop: the agent weather_agent with both tools; the Runner loops until the model
    answers."""
    tools = [function_tool(get_weather), function_tool(get_time)]
    return run_tools(model, tools, AGENT_PROMPT, AGENT_NAME)


LAYERS = {"L0": pipeline, "L3": zero_code, "L3-auto": bundle}
SCENARIOS = {
    "agent.loop": agent_loop,
    "chat.basic": chat,
    "chat.cached": chat,
    "chat.error": chat_rate_limited,
    "tool.call": tool_call,
}

if __name__ == "__main__":
    sys.exit(main(LAYERS, SCENARIOS))
