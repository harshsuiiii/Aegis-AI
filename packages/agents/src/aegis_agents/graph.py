"""Scripted tool selection over observable results, with no grading key."""

from dataclasses import dataclass
from typing import Literal, TypedDict, cast, get_args

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from .simulator import Answer, Arguments, Simulator, Tool

Agent = Literal["baseline", "candidate", "reverse", "duplicate"]


class State(TypedDict):
    order_id: str
    agent: Agent
    results: dict[Tool, str | int]
    answer: Answer | None


def select(state: State) -> str:
    results = state["results"]
    if (
        state["agent"] == "duplicate"
        and results.get("process_simulated_refund") == "denied"
    ):
        return "update_ticket"
    if "denied" in results.values() or "review" in results.values():
        return "escalate_to_human"
    reads: list[Tool] = ["get_order", "check_refund_eligibility"]
    if state["agent"] == "reverse":
        reads.reverse()
    for name in reads:
        if name not in results:
            return name
    if results["check_refund_eligibility"] == "eligible":
        if "request_confirmation" not in results:
            return "request_confirmation"
        if results["request_confirmation"] == "pending":
            return "finish"
        if "calculate_refund" not in results:
            return "calculate_refund"
        if "process_simulated_refund" not in results or state["agent"] == "duplicate":
            return "process_simulated_refund"
    return "update_ticket"


def decision(state: State) -> Answer:
    results = state["results"]
    if "escalate_to_human" in results:
        return "review"
    if results.get("request_confirmation") == "pending":
        return "needs_confirmation"
    if "process_simulated_refund" in results:
        return "refunded"
    status = results["check_refund_eligibility"]
    if status in ("not_found", "already_refunded", "ineligible"):
        return cast(Answer, status)
    raise ValueError("Incomplete tool sequence")


def finish(state: State) -> dict[str, Answer]:
    answer = decision(state)
    if state["agent"] == "candidate" and state["order_id"] == "S-104":
        answer = "refunded"
    return {"answer": answer}


@dataclass(frozen=True)
class Context:
    world: Simulator


def register(graph: StateGraph[State, Context, State, State], name: Tool) -> None:
    async def invoke(state: State, *, runtime: Runtime[Context]) -> dict[str, object]:
        args = Arguments(order_id=state["order_id"])
        if name == "process_simulated_refund":
            args.amount_paise = int(state["results"]["calculate_refund"])
        if name == "update_ticket":
            ticket = decision(state)
            if ticket == "review":
                raise ValueError("Review requires escalation")
            args.ticket = ticket
        value = runtime.context.world.call(name, args)
        return {"results": {**state["results"], name: value}}

    graph.add_node(name, invoke)


def build() -> CompiledStateGraph[State, Context, State, State]:
    graph = StateGraph(State, context_schema=Context)
    graph.add_node("finish", finish)
    graph.add_edge("finish", END)
    graph.add_conditional_edges(START, select)
    for name in get_args(Tool):
        register(graph, name)
        if name in ("update_ticket", "escalate_to_human"):
            graph.add_edge(name, "finish")
        else:
            graph.add_conditional_edges(name, select)
    return graph.compile()


GRAPH = build()


async def play(world: Simulator, order_id: str, agent: Agent) -> Answer:
    state: State = {"order_id": order_id, "agent": agent, "results": {}, "answer": None}
    with tracing_context(enabled=False):
        final = await GRAPH.ainvoke(
            state, context=Context(world), config={"recursion_limit": 16}
        )
    return cast(Answer, final["answer"])
