"""Executes the graph for one run. The CLI, the API, the evals and the tests all use
this same code path. It handles three ways a run can stop:

  completed            graph reached END
  awaiting_approval    graph paused on interrupt() at the human gate
  crashed              an unhandled exception escaped a node; state up to the last
                       completed step is in the checkpointer, and `resume()` continues it
"""

from __future__ import annotations

import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from langgraph.types import Command

from .context import RunContext


@dataclass
class RunOutcome:
    run_id: str
    status: str  # success | degraded | failed | rejected | awaiting_approval | crashed
    state: dict = field(default_factory=dict)
    error: str | None = None
    duration_s: float = 0.0


def _config(run_id: str, ctx: RunContext, tags: list[str] | None = None) -> dict:
    return {
        "configurable": {"thread_id": run_id},
        "recursion_limit": 40,  # hard ceiling on graph steps, so no run can loop forever
        "run_name": "resilient-agents",
        "tags": ["resilient-agents", ctx.settings.provider, *(tags or [])],
        "metadata": {"run_id": run_id, "faults": [f.model_dump() for f in ctx.chaos.config.faults]},
    }


async def _drive(graph, inp: Any, run_id: str, ctx: RunContext, on_event: Callable[[dict], None],
                 tags: list[str] | None = None) -> RunOutcome:
    cfg = _config(run_id, ctx, tags)
    t0 = time.perf_counter()
    try:
        async for mode, chunk in graph.astream(inp, cfg, context=ctx, stream_mode=["custom", "updates"],
                                               durability="sync"):
            if mode == "custom":
                on_event(chunk)
            elif mode == "updates" and isinstance(chunk, dict) and "__interrupt__" in chunk:
                payload = [getattr(i, "value", i) for i in chunk["__interrupt__"]]
                on_event({"type": "interrupt", "ts": time.time(), "payload": payload})
    except Exception as e:  # a node crashed past every guard
        on_event({"type": "crash", "ts": time.time(), "error": f"{type(e).__name__}: {e}",
                  "trace": traceback.format_exc(limit=3)})
        snap = await graph.aget_state(cfg)
        return RunOutcome(run_id, "crashed", dict(snap.values), f"{type(e).__name__}: {e}",
                          time.perf_counter() - t0)

    snap = await graph.aget_state(cfg)
    values = dict(snap.values)
    if snap.next:  # paused
        status = "awaiting_approval" if snap.interrupts else "paused"
    else:
        status = values.get("status", "success")
    return RunOutcome(run_id, status, values, None, time.perf_counter() - t0)


async def start(graph, question: str, run_id: str, ctx: RunContext, on_event: Callable[[dict], None],
                tags: list[str] | None = None) -> RunOutcome:
    return await _drive(graph, {"question": question}, run_id, ctx, on_event, tags)


async def resume(graph, run_id: str, ctx: RunContext, on_event: Callable[[dict], None]) -> RunOutcome:
    """Continue a crashed run from its last checkpoint. Steps that already completed
    (e.g. all the worker calls) are not re-executed."""
    on_event({"type": "resume", "ts": time.time()})
    return await _drive(graph, None, run_id, ctx, on_event, ["resumed"])


async def answer_interrupt(graph, run_id: str, ctx: RunContext, approve: bool,
                           on_event: Callable[[dict], None]) -> RunOutcome:
    return await _drive(graph, Command(resume={"approve": approve}), run_id, ctx, on_event, ["human"])


def recovery_checker(state: dict):
    """Returns f(incident) -> bool: was this fault recovered by the end of the run?

    A call-level fault is recovered if the call eventually succeeded. A task-level fault
    (crash, rejected output) is recovered if that task, or the task a re-plan created to
    replace it, was accepted in the end."""
    tasks = state.get("tasks", [])
    accepted = set((state.get("decision") or {}).get("accepted", []))
    replaced_by = {t["replaces"]: t["id"] for t in tasks if t.get("replaces")}

    def recovered(i: dict) -> bool:
        if i.get("recovered"):
            return True
        tid, seen = i.get("task_id"), set()
        while tid and tid not in seen:
            if tid in accepted:
                return True
            seen.add(tid)
            tid = replaced_by.get(tid)
        return False

    return recovered


def summarize(state: dict) -> dict:
    """Reliability scorecard for a finished run."""
    usage = state.get("usage", [])
    incidents = state.get("incidents", [])
    from .config import PRICING

    tokens_in = sum(u["input_tokens"] for u in usage)
    tokens_out = sum(u["output_tokens"] for u in usage)
    cost = sum((u["input_tokens"] * PRICING.get(u["model"], (0, 0))[0]
                + u["output_tokens"] * PRICING.get(u["model"], (0, 0))[1]) / 1e6 for u in usage)
    by_role: dict[str, dict] = {}
    for u in usage:
        r = by_role.setdefault(u["role"], {"calls": 0, "tokens": 0, "latency_ms": 0})
        r["calls"] += 1
        r["tokens"] += u["input_tokens"] + u["output_tokens"]
        r["latency_ms"] += u["latency_ms"]
    tasks = state.get("tasks", [])
    results = state.get("results", {})
    _recovered = recovery_checker(state)

    return {
        "status": state.get("status"),
        "tasks": len([t for t in tasks if not t.get("abandoned")]),
        "replans": state.get("replans", 0),
        "judge_rounds": state.get("judge_rounds", 0),
        "llm_calls": len(usage),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "est_cost_usd": round(cost, 5),
        "faults_total": len(incidents),
        "faults_injected": sum(1 for i in incidents if i.get("injected")),
        "faults_recovered": sum(1 for i in incidents if _recovered(i)),
        "worker_retries": sum(max(0, r["round"] - 1) for r in results.values()),
        "fallbacks_used": sum(len(r.get("fallbacks", [])) for r in results.values()),
        "by_role": by_role,
        "judge_modes": sorted({s.get("judge", "llm") for s in state.get("scores", {}).values()}),
        "dropped": (state.get("decision") or {}).get("dropped", []),
    }
