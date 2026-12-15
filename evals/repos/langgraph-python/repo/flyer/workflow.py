"""The workflow: one graph step that asks the chat model for a headline."""

from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

PROMPT = "Suggest a short headline for a school bake sale flyer."


class State(TypedDict):
    reply: Any


@dataclass(frozen=True)
class Headline:
    text: str
    model: str | None
    input_tokens: int | None
    output_tokens: int | None


def build(chat_model: Any) -> Any:
    """START -> write -> END."""

    def write(state: State) -> State:
        return {"reply": chat_model.invoke([("user", PROMPT)])}

    graph = StateGraph(State)
    graph.add_node("write", write)
    graph.add_edge(START, "write")
    graph.add_edge("write", END)
    return graph.compile()


def headline(chat_model: Any) -> Headline:
    message = build(chat_model).invoke({"reply": None})["reply"]
    usage = message.usage_metadata or {}
    return Headline(
        text=str(message.content).strip(),
        model=message.response_metadata.get("model_name"),
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
    )
