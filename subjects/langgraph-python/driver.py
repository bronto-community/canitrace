"""Driver for langgraph-python: runs one canitrace scenario against the mock (ADR-0013).

A LangGraph graph per scenario whose model node makes non-streamed ``ChatOpenAI.invoke`` calls with
``max_retries=0``, so a 429 stays one request. The chat scenarios run a one-node graph (START ->
model -> END). The tool scenarios (ADR-0033) run the tool-calling graph LangGraph's prebuilt
``ToolNode`` and ``tools_condition`` are for: a model node bound to the tools, a tools node, and a
conditional edge that routes to the tools while the last reply asks for one and ends otherwise.
LangGraph 1.x deprecates its own prebuilt agent, ``create_react_agent``, in favour of
``langchain.agents.create_agent``, which needs the langchain package this application does not
install (langgraph-prebuilt 1.1.3, ``chat_agent_executor.py``); ``ToolNode``'s docstring names
custom workflows as its use. So agent.loop invokes a graph the application defines, a workflow
(``agent_entrypoint``), compiled with the name weather_agent. The sandbox wiring comes
from the environment: OPENAI_BASE_URL and OPENAI_API_KEY (the mock), OTEL_EXPORTER_OTLP_ENDPOINT
(the collector), CANITRACE_SCENARIO and CANITRACE_REQUEST_MODEL (what to do) and CANITRACE_LAYER
(baked into the image). The pipeline, the exit codes and the flush at exit are shared with the
other Python framework drivers (``canitrace_driver``, from subjects/_shared/python).

- L0 imports the application's telemetry set-up first (subjects/_shared/python/telemetry.py,
  ADR-0029): the OpenTelemetry SDK with OTLP export, as an application starts it. Nothing else.
- L1 turns on LangGraph's own tracing (LangSmith, in langchain-core) in OpenTelemetry-only mode,
  through the layer's configuration. LangSmith picks up the global tracer provider L0's set-up
  installs. Its runs are handed to OpenTelemetry by a background thread, so the driver waits for
  it before flushing; errors LangSmith logs while exporting count as failed exports.
- L3 is started under opentelemetry-instrument, its declared start command. The release of the
  LangChain instrumentation requires the langchain package, which this application does not
  install, so opentelemetry-instrument skips it; the driver checks that the SDK is in place and
  that the instrumentation is either active or declined for that reason, nothing else.
- L3-auto is the OpenTelemetry project's zero-code bundle as shipped (ADR-0019), also under
  opentelemetry-instrument. The driver checks only the SDK: which instrumentations the bundle brings
  is what is measured.
"""

import os
import sys
from typing import Any, TypedDict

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
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

INSTRUMENTATION = "opentelemetry-instrumentation-genai-langchain"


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
    """The SDK opentelemetry-instrument set up, and the instrumentation in place or declined
    because the langchain package it declares is not installed."""
    from importlib.metadata import distribution

    from opentelemetry.instrumentation.dependencies import get_dist_dependency_conflicts
    from opentelemetry.instrumentation.genai.langchain import LangChainInstrumentor

    telemetry = pipeline()
    if LangChainInstrumentor().is_instrumented_by_opentelemetry:
        return telemetry
    conflict = get_dist_dependency_conflicts(distribution(INSTRUMENTATION))
    if conflict is None or "langchain" not in str(conflict):
        raise SetupError("zero-code did not instrument langchain")
    print(
        f"{INSTRUMENTATION} is installed and declines this application: {conflict}", file=sys.stderr
    )
    return telemetry


class State(TypedDict):
    reply: AIMessage | None


def chat_model(name: str) -> ChatOpenAI:
    return ChatOpenAI(model=name, base_url=os.environ["OPENAI_BASE_URL"], max_retries=0, timeout=30)


def graph(name: str) -> Any:
    """START -> model -> END; the model node asks the chat model once."""
    model_ = chat_model(name)

    def model(state: State) -> State:
        return {"reply": model_.invoke([("user", PROMPT)])}

    builder = StateGraph(State)
    builder.add_node("model", model)
    builder.add_edge(START, "model")
    builder.add_edge("model", END)
    return builder.compile()


def run(name: str) -> AIMessage:
    message = graph(name).invoke({"reply": None})["reply"]
    if not isinstance(message, AIMessage):
        raise TypeError(f"the graph returned {message!r}")
    return message


def chat(name: str) -> int:
    message = run(name)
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
        run(name)
    except openai.RateLimitError as error:
        report(outcome="rate_limited", status=error.status_code, code=error.code)
        return 0
    report(outcome="unexpected_success")
    return 1


def tool_graph(name: str, tools: list[Any], graph_name: str | None = None) -> Any:
    """START -> model; model -> tools while the last reply asks for a tool, else END;
    tools -> model. The model node asks the chat model, bound to the tools, with the messages so
    far; ToolNode runs the tools the reply asks for."""
    bound = chat_model(name).bind_tools(tools)

    def model(state: MessagesState) -> dict[str, Any]:
        return {"messages": [bound.invoke(state["messages"])]}

    builder = StateGraph(MessagesState)
    builder.add_node("model", model)
    builder.add_node("tools", ToolNode(tools))
    builder.add_edge(START, "model")
    builder.add_conditional_edges("model", tools_condition, {"tools": "tools", END: END})
    builder.add_edge("tools", "model")
    return builder.compile(name=graph_name)


def run_tools(name: str, tools: list[Any], prompt: str, graph_name: str | None = None) -> int:
    state = tool_graph(name, tools, graph_name).invoke({"messages": [HumanMessage(prompt)]})
    replies = [m for m in state["messages"] if isinstance(m, AIMessage)]
    called = [call["name"] for m in replies for call in m.tool_calls]
    reasons = [m.response_metadata.get("finish_reason") for m in replies]
    report(
        outcome="completed",
        ids=[m.response_metadata.get("id") for m in replies],
        finish_reasons=reasons,
        tools_called=called,
    )
    expected = [t.__name__ for t in tools]
    return 0 if called == expected and len(replies) == len(tools) + 1 else 1


def tool_call(name: str) -> int:
    """tool.call: one tool round trip through the graph: the model asks for get_weather, the
    tools node runs it, the model answers."""
    return run_tools(name, [get_weather], TOOL_PROMPT)


def agent_loop(name: str) -> int:
    """agent.loop: the same graph, named weather_agent, with both tools; it loops until the
    model answers."""
    return run_tools(name, [get_weather, get_time], AGENT_PROMPT, AGENT_NAME)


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
