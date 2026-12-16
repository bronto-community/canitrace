"""Driver for langchain-python: runs one canitrace scenario against the mock (ADR-0013).

One non-streamed ``ChatOpenAI.invoke`` per model call, with ``max_retries=0`` so a 429 stays one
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
from langchain.agents import create_agent
from langchain.messages import AIMessage, AnyMessage, HumanMessage
from langchain.tools import tool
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


def tool_call(name: str) -> int:
    """tool.call: one tool round trip, the application running the tool, as LangChain's tool
    calling guide shows it: the tool bound to the model (sent on every request), the tool
    called with the model's tool call, which returns a ToolMessage, and the model called again
    with the conversation."""
    weather = tool(get_weather)
    bound = model(name).bind_tools([weather])
    messages: list[AnyMessage] = [HumanMessage(TOOL_PROMPT)]
    first = bound.invoke(messages)
    messages.append(first)
    messages += [weather.invoke(call) for call in first.tool_calls]
    second = bound.invoke(messages)
    reasons = [m.response_metadata.get("finish_reason") for m in (first, second)]
    report(
        outcome="completed",
        ids=[first.response_metadata.get("id"), second.response_metadata.get("id")],
        finish_reasons=reasons,
        tool_results=len(first.tool_calls),
    )
    return 0 if reasons == ["tool_calls", "stop"] and len(first.tool_calls) == 1 else 1


def agent_loop(name: str) -> int:
    """agent.loop: LangChain's prebuilt agent, ``create_agent``, named weather_agent, with both
    tools; the agent runs the loop until the model answers."""
    agent = create_agent(model(name), tools=[get_weather, get_time], name=AGENT_NAME)
    state = agent.invoke({"messages": [HumanMessage(AGENT_PROMPT)]})
    replies = [m for m in state["messages"] if isinstance(m, AIMessage)]
    called = [call["name"] for m in replies for call in m.tool_calls]
    report(
        outcome="completed",
        ids=[m.response_metadata.get("id") for m in replies],
        tools_called=called,
    )
    return 0 if called == ["get_weather", "get_time"] and len(replies) == 3 else 1


LAYERS = {
    "L0": pipeline,
    "L1": langsmith_otel,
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
