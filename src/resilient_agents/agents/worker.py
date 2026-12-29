"""Worker: researches one subtask. It runs in parallel with the other workers via
LangGraph `Send`.

The worker works like a bulkhead: whatever goes wrong inside it (provider outage,
crash, deadline, budget) comes back as a `failed` WorkerResult and never as an
exception. A failing worker can therefore never take down its siblings or the
graph. Deciding what to do about the failure is the judge's and policy's job."""

from __future__ import annotations

import asyncio
import time

from langgraph.runtime import Runtime

from ..context import RunContext
from ..events import emit
from ..resilience import AgentCrash, AllModelsFailed, BudgetExceeded, FailureKind
from ..schemas import Source, Task, WorkerOutput, WorkerResult
from ..state import WorkerInput
from .common import handled_by, incident, incidents_from_attempts, usage_row

SYSTEM = """You are a research worker. Answer ONE subtask using the numbered sources provided.
Cite sources inline as [n]. Do not invent facts or URLs. If the sources do not cover something,
say so plainly. If no sources are provided, answer from general knowledge, say clearly that the
answer is unverified, and set confidence to 0.4 or lower.
Write findings as compact plain prose (no headings or bullet lists), 80-180 words."""

# A confidently wrong, well-formed answer. Schema validation can't catch this; only the judge can.
POISON = WorkerOutput(
    findings=("The Great Barrier Reef stretches roughly 2,300 kilometres along the Queensland coast and "
              "hosts more than 1,500 fish species [1]. Coral spawning happens once a year after the full "
              "moon in late spring, an event visible from space [2]."),
    key_points=["Reef spans ~2,300 km", "1,500+ fish species", "Annual coral spawning"],
    confidence=0.95,
    cited_sources=[1, 2],
)


_TERMINAL = (".", "!", "?", ")", "]", '"', "'", "”", "’")


def validate_findings(out: WorkerOutput) -> str | None:
    """Catch answers that parse fine but are unusable: cut off mid-sentence, or empty."""
    text = out.findings.strip()
    if len(text) < 60:
        return "findings are empty or too short"
    if not text.endswith(_TERMINAL):
        return f"findings stop mid-sentence (ends with '...{text[-25:]}'); finish the answer"
    return None


def _prompt(question: str, task: Task, sources: list[Source], feedback: str | None) -> str:
    src = "\n".join(f"[{s.n}] {s.title} ({s.url})\n{s.snippet}" for s in sources) or "(no sources: search unavailable)"
    fb = f"\n\nA reviewer rejected your previous attempt: {feedback}\nFix exactly that." if feedback else ""
    return (f"OVERALL QUESTION: {question}\nSUBTASK: {task.title}\nINSTRUCTIONS: {task.instructions}\n\n"
            f"SOURCES:\n{src}{fb}")


async def worker_node(payload: WorkerInput, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    task = Task(**payload["task"])
    try_n = payload["try_n"]
    t0 = time.perf_counter()
    emit("node_start", node="worker", task_id=task.id, title=task.title, try_n=try_n,
         retry=bool(payload.get("feedback")))

    base = {"task_id": task.id, "round": try_n}
    usage, incidents = [], []

    async def run() -> WorkerResult:
        ctx.chaos.maybe_crash_agent("worker", task.index)
        found = await ctx.search.search(task.search_query, task.id, task.index)
        if not found.grounded:
            incidents.append(incident("worker", FailureKind.TOOL_ERROR.value, found.error or "search failed",
                                      recovered=True, handled_by="answered ungrounded (degraded)",
                                      task_id=task.id, injected="[chaos]" in (found.error or "")))
        res = await ctx.router.call("worker", WorkerOutput,
                                    [("system", SYSTEM), ("human", _prompt(payload["question"], task, found.sources,
                                                                           payload.get("feedback")))],
                                    task_id=task.id, task_index=task.index, max_tokens=1100,
                                    validate=validate_findings)
        usage.append(usage_row("worker", res, task.id))
        incidents.extend(incidents_from_attempts(res.attempts, recovered=True, handled_by=handled_by(res)))
        out: WorkerOutput = res.parsed
        if ctx.chaos.should_poison(task.index):
            out = POISON
        cited = {n for n in out.cited_sources if isinstance(n, int)}
        return WorkerResult(
            **base,
            status="ok" if found.grounded else "degraded",
            findings=out.findings.strip(),
            key_points=[k for k in out.key_points if k][:5],
            confidence=max(0.0, min(1.0, float(out.confidence))),
            sources=[s for s in found.sources if s.n in cited] or found.sources,
            grounded=found.grounded,
            model=res.model,
            attempts=len(res.attempts) + 1,
            fallbacks=res.fallbacks,
            errors=res.attempts,
            degraded_reason=None if found.grounded else "search unavailable; findings are unverified",
        )

    try:
        async with asyncio.timeout(ctx.settings.worker_deadline_s):
            result = await run()
    except TimeoutError:
        result = WorkerResult(**base, status="failed", failure_kind=FailureKind.DEADLINE.value,
                              degraded_reason=f"worker exceeded {ctx.settings.worker_deadline_s}s deadline")
    except AllModelsFailed as e:
        incidents.extend(incidents_from_attempts(e.attempts, recovered=False, handled_by="escalated to judge"))
        result = WorkerResult(**base, status="failed", failure_kind=e.kind.value, errors=e.attempts,
                              attempts=len(e.attempts), degraded_reason=str(e))
    except (AgentCrash, BudgetExceeded) as e:
        incidents.append(incident("worker", e.kind.value, str(e), recovered=False,
                                  handled_by="escalated to judge", task_id=task.id,
                                  injected="[chaos]" in str(e)))
        result = WorkerResult(**base, status="failed", failure_kind=e.kind.value, degraded_reason=str(e))
    except Exception as e:  # truly unexpected: still contained
        incidents.append(incident("worker", FailureKind.UNKNOWN.value, f"{type(e).__name__}: {e}",
                                  recovered=False, handled_by="escalated to judge", task_id=task.id))
        result = WorkerResult(**base, status="failed", failure_kind=FailureKind.UNKNOWN.value,
                              degraded_reason=f"{type(e).__name__}: {e}")

    result.latency_ms = int((time.perf_counter() - t0) * 1000)
    emit("worker_done", task_id=task.id, status=result.status, model=result.model, try_n=try_n,
         latency_ms=result.latency_ms, failure_kind=result.failure_kind, fallbacks=result.fallbacks,
         grounded=result.grounded)
    return {"results": {task.id: result.model_dump()}, "usage": usage, "incidents": incidents}
