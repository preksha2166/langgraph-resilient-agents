"""Planner: breaks the question into independent subtasks. On a re-plan it gets the
list of permanently failed subtasks and produces replacements that cover the same
information from a different angle."""

from __future__ import annotations

from langgraph.runtime import Runtime

from ..context import RunContext
from ..events import emit
from ..resilience import AllModelsFailed, BudgetExceeded
from ..schemas import PlanOutput, Task
from ..state import GraphState
from .common import handled_by, incident, incidents_from_attempts, usage_row

SYSTEM = """You are the planning agent in a research pipeline. Break the user's question into
independent subtasks that separate workers can research IN PARALLEL with web search.
Rules: subtasks must not depend on each other; together they must fully answer the question;
each needs a concrete, searchable query. Do not answer the question yourself."""


def _initial_prompt(question: str, n: int) -> str:
    return f"QUESTION: {question}\n\nProduce exactly {n} subtasks."


def _replan_prompt(question: str, failed: list[dict], keep: list[dict], k: int) -> str:
    failed_txt = "\n".join(f"- {t['title']}: {t['instructions']}" for t in failed)
    keep_txt = "\n".join(f"- {t['title']}" for t in keep) or "- (none)"
    return (f"QUESTION: {question}\n\nREPLAN. These subtasks failed permanently (their worker could not complete them):\n"
            f"{failed_txt}\n\nThese already succeeded and must NOT be repeated:\n{keep_txt}\n\n"
            f"Produce exactly {k} subtasks that recover the missing information from a different angle "
            f"(different framing and search query).")


async def planner_node(state: GraphState, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    question = state["question"]
    old_tasks = state.get("tasks") or []
    decision = state.get("decision") or {}
    replanning = decision.get("action") == "replan"

    if replanning:
        failed_ids = set(decision["replan"])
        failed = [t for t in old_tasks if t["id"] in failed_ids]
        keep = [t for t in old_tasks if t["id"] not in failed_ids and not t.get("abandoned")]
        n = len(failed)
        prompt = _replan_prompt(question, failed, keep, n)
        emit("node_start", node="planner", mode="replan", failed=list(failed_ids))
    else:
        failed, n = [], ctx.n_workers
        prompt = _initial_prompt(question, n)
        emit("node_start", node="planner", mode="plan", n=n)

    out: dict = {"usage": [], "incidents": []}
    try:
        ctx.chaos.maybe_crash_agent("planner", None)
        res = await ctx.router.call("planner", PlanOutput, [("system", SYSTEM), ("human", prompt)],
                                    max_tokens=1200)
        plan: PlanOutput = res.parsed
        planned = [p for p in plan.tasks if p.title.strip() and p.search_query.strip()][:n]
        if not planned:
            raise ValueError("planner returned no usable subtasks")
        strategy = plan.strategy
        out["usage"].append(usage_row("planner", res))
        out["incidents"] += incidents_from_attempts(res.attempts, recovered=True, handled_by=handled_by(res))
    except (AllModelsFailed, BudgetExceeded, ValueError, Exception) as e:
        # Degraded plan: one task that is the question itself. The run continues.
        attempts = getattr(e, "attempts", [])
        out["incidents"] += incidents_from_attempts(attempts, recovered=True, handled_by="fallback single-task plan")
        out["incidents"].append(incident("planner", getattr(getattr(e, "kind", None), "value", "unknown"),
                                         f"planner failed: {e}", recovered=True,
                                         handled_by="fallback single-task plan",
                                         injected="[chaos]" in str(e)))
        emit("degraded", node="planner", reason="planner unavailable; using single-task fallback plan")
        from ..schemas import PlannedTask

        src = failed or [{"title": "Answer the question directly", "instructions": question}]
        planned = [PlannedTask(title=f"{t['title']} (fallback)", instructions=t["instructions"],
                               search_query=question[:200]) for t in src]
        strategy = "Fallback plan: planner unavailable."

    start = len(old_tasks)
    new_tasks = []
    for i, p in enumerate(planned):
        idx = start + i + 1
        new_tasks.append(Task(id=f"t{idx}", index=idx, title=p.title.strip(), instructions=p.instructions.strip(),
                              search_query=p.search_query.strip()[:300],
                              replaces=failed[i]["id"] if replanning and i < len(failed) else None).model_dump())

    if replanning:
        failed_ids = {t["id"] for t in failed}
        tasks = [{**t, "abandoned": True} if t["id"] in failed_ids else t for t in old_tasks] + new_tasks
        out["replans"] = state.get("replans", 0) + 1
    else:
        tasks = new_tasks
        out["replans"] = 0
        out["plan_strategy"] = strategy

    emit("plan", tasks=[{k: t[k] for k in ("id", "title", "search_query", "replaces")} for t in new_tasks],
         strategy=strategy, replan=replanning)
    out["tasks"] = tasks
    return out
