"""The LangGraph wiring.

    START -> planner --Send x N--> worker (parallel) --> judge --+--> synthesizer -> END
                ^                    ^                           |
                |                    +------ retry (Send) -------+
                +---------------------- replan ------------------+
                                     human_gate (optional, on degrade)

The judge's policy decision drives the routing, so every retry, re-plan or degrade
shows up as an explicit edge in the trace instead of being hidden inside a node."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from .agents.judge import judge_node
from .agents.planner import planner_node
from .agents.synthesizer import human_gate_node, synthesizer_node
from .agents.worker import worker_node
from .context import RunContext
from .events import emit
from .state import GraphState, WorkerInput


def _send(state: GraphState, task: dict, try_n: int, feedback: str | None) -> Send:
    return Send("worker", WorkerInput(question=state["question"], task=task, try_n=try_n, feedback=feedback))


def fan_out(state: GraphState) -> list[Send] | str:
    """After planning: dispatch every task that has no result yet."""
    results = state.get("results", {})
    todo = [t for t in state["tasks"] if not t.get("abandoned") and t["id"] not in results]
    if not todo:
        return "judge"
    emit("fan_out", task_ids=[t["id"] for t in todo])
    return [_send(state, t, 1, None) for t in todo]


def route_after_judge(state: GraphState, runtime: Runtime[RunContext]) -> list[Send] | str:
    d = state["decision"]
    action = d["action"]
    if action == "retry":
        tasks = {t["id"]: t for t in state["tasks"]}
        results = state.get("results", {})
        emit("fan_out", task_ids=d["retry"], retry=True)
        return [_send(state, tasks[tid], results.get(tid, {}).get("round", 0) + 1, d["feedback"].get(tid))
                for tid in d["retry"]]
    if action == "replan":
        return "planner"
    if action == "degrade" and runtime.context.require_approval:
        return "human_gate"
    return "synthesizer"


def after_human(state: GraphState) -> str:
    return END if state.get("status") == "rejected" else "synthesizer"


def build_graph(checkpointer=None):
    g = StateGraph(GraphState, context_schema=RunContext)
    g.add_node("planner", planner_node)
    g.add_node("worker", worker_node, input_schema=WorkerInput)
    g.add_node("judge", judge_node)
    g.add_node("human_gate", human_gate_node)
    g.add_node("synthesizer", synthesizer_node)

    g.add_edge(START, "planner")
    g.add_conditional_edges("planner", fan_out, ["worker", "judge"])
    g.add_edge("worker", "judge")
    g.add_conditional_edges("judge", route_after_judge, ["worker", "planner", "human_gate", "synthesizer"])
    g.add_conditional_edges("human_gate", after_human, ["synthesizer", END])
    g.add_edge("synthesizer", END)
    return g.compile(checkpointer=checkpointer, name="resilient-agents")
