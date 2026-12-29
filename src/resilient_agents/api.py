"""FastAPI service: starts runs, streams their events over SSE, resumes crashed runs
from the SQLite checkpoint, and answers human-approval interrupts. It serves the UI
from /static as well.

    uv run uvicorn resilient_agents.api:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from . import runner
from .chaos import SCENARIOS, ChaosConfig, Fault, scenario_config
from .config import get_settings
from .context import RunContext, build_context
from .graph import build_graph
from .resilience import QUOTAS
from .telemetry import configure_tracing, tracing_status

STATIC = Path(__file__).parent / "static"
SETTINGS = get_settings()
RUNS_PER_IP_PER_HOUR = int(os.getenv("RA_RUNS_PER_IP_PER_HOUR", "20"))
# Groq's free tier allows 100 requests/day per model, and one run makes about 6-12 requests.
LIVE_RUNS_PER_DAY = int(os.getenv("RA_LIVE_RUNS_PER_DAY", "40"))
_live_runs: deque = deque()


@dataclass
class RunRecord:
    id: str
    question: str
    scenario: str | None
    faults: list[dict]
    provider: str
    ctx: RunContext
    status: str = "running"
    events: list[dict] = field(default_factory=list)
    subscribers: set = field(default_factory=set)
    created: float = field(default_factory=time.time)
    outcome: runner.RunOutcome | None = None
    task: asyncio.Task | None = None

    def push(self, event: dict) -> None:
        event.setdefault("seq", len(self.events))
        self.events.append(event)
        for q in list(self.subscribers):
            q.put_nowait(event)

    def public(self) -> dict:
        state = self.outcome.state if self.outcome else {}
        summary = runner.summarize(state) if state else None
        rec_ok = runner.recovery_checker(state)
        incidents = [{**i, "recovered_final": rec_ok(i)} for i in state.get("incidents", [])]
        # Process crashes happen *outside* any node, so they can't write to graph
        # state. Recover them from the event log instead.
        crashes = [e for e in self.events if e["type"] == "crash"]
        survived = self.status not in ("crashed", "running")
        for c in crashes:
            incidents.insert(0, {"role": "process", "task_id": None, "model": None, "kind": "hard_crash",
                                 "message": c["error"], "injected": "[chaos]" in c["error"],
                                 "recovered": survived, "recovered_final": survived,
                                 "handled_by": "resumed from SQLite checkpoint"})
        if summary and crashes:
            summary["faults_total"] += len(crashes)
            summary["faults_injected"] += sum(1 for c in crashes if "[chaos]" in c["error"])
            summary["faults_recovered"] += len(crashes) if survived else 0
            summary["crashes_survived"] = len(crashes) if survived else 0
        return {
            "id": self.id, "question": self.question, "scenario": self.scenario, "faults": self.faults,
            "provider": self.provider, "status": self.status, "created": self.created,
            "report": state.get("final_report"), "summary": summary,
            "tasks": state.get("tasks", []), "results": state.get("results", {}),
            "scores": state.get("scores", {}), "incidents": incidents,
            "breakers": {m: b.snapshot() for m, b in self.ctx.router.breakers.items()},
            "error": self.outcome.error if self.outcome else None,
        }


class RunStore(OrderedDict):
    """Most recent N runs, in memory. Checkpoints themselves live in SQLite."""

    def add(self, rec: RunRecord, limit: int = 50) -> None:
        self[rec.id] = rec
        while len(self) > limit:
            self.popitem(last=False)


RUNS = RunStore()
_ip_hits: dict[str, deque] = defaultdict(deque)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_tracing()
    async with AsyncSqliteSaver.from_conn_string(SETTINGS.checkpoint_db) as saver:
        app.state.graph = build_graph(saver)
        yield


app = FastAPI(title="Resilient Agents", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class RunRequest(BaseModel):
    question: str = Field(min_length=8, max_length=300)
    scenario: str | None = None
    faults: list[Fault] | None = None
    provider: str | None = Field(default=None, pattern="^(groq|simulated)$")
    workers: int | None = Field(default=None, ge=1, le=5)
    require_approval: bool = False


class ApproveRequest(BaseModel):
    approve: bool


def _rate_limit(request: Request) -> None:
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
    hits = _ip_hits[ip]
    now = time.time()
    while hits and now - hits[0] > 3600:
        hits.popleft()
    if len(hits) >= RUNS_PER_IP_PER_HOUR:
        raise HTTPException(429, "Hourly run limit reached for this demo. Try simulated mode, or run it locally.")
    hits.append(now)


def _live_budget() -> None:
    now = time.time()
    while _live_runs and now - _live_runs[0] > 86400:
        _live_runs.popleft()
    blocked = QUOTAS.snapshot()
    if all(m in blocked for m in SETTINGS.chains["worker"]):
        raise HTTPException(429, "Every worker model has used its Groq daily quota (free tier: 100 requests/day "
                                 f"per model; resets in ~{min(blocked.values()) // 60} min). Simulated mode still works.")
    if len(_live_runs) >= LIVE_RUNS_PER_DAY:
        raise HTTPException(429, "This demo's daily budget of live runs is used up (Groq free tier). "
                                 "Simulated mode still works, or clone the repo and use your own key.")
    _live_runs.append(now)


def _active() -> int:
    return sum(1 for r in RUNS.values() if r.status == "running")


async def _execute(rec: RunRecord, coro) -> None:
    try:
        out = await coro
    except Exception as e:  # never leave a run stuck in "running"
        out = runner.RunOutcome(rec.id, "crashed", {}, f"{type(e).__name__}: {e}")
    rec.outcome = out
    rec.status = out.status
    rec.push({"type": "run_end", "ts": time.time(), "status": out.status, "error": out.error,
              "duration_s": round(out.duration_s, 2)})


# ------------------------------------------------------------------- routes


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health():
    return {"ok": True, "groq": SETTINGS.groq_available, "tavily": SETTINGS.tavily_available,
            "default_provider": SETTINGS.provider if SETTINGS.groq_available else "simulated",
            "tracing": tracing_status(), "active_runs": _active(), "quota_blocked": QUOTAS.snapshot(),
            "live_runs_today": len(_live_runs), "live_runs_per_day": LIVE_RUNS_PER_DAY, "max_concurrent_runs": SETTINGS.max_concurrent_runs,
            "chains": SETTINGS.chains}


@app.get("/api/scenarios")
async def scenarios():
    return [{"id": s.id, "title": s.title, "story": s.story, "expect": s.expect,
             "faults": [f.model_dump() for f in s.faults]} for s in SCENARIOS.values()]


@app.get("/api/graph")
async def graph_mermaid(request: Request):
    return {"mermaid": request.app.state.graph.get_graph().draw_mermaid()}


@app.post("/api/runs")
async def create_run(body: RunRequest, request: Request):
    if body.scenario and body.scenario not in SCENARIOS:
        raise HTTPException(400, f"unknown scenario {body.scenario}")
    if _active() >= SETTINGS.max_concurrent_runs:
        raise HTTPException(429, "Too many runs in progress. Try again in a few seconds.")
    provider = body.provider or ("groq" if SETTINGS.groq_available else "simulated")
    if provider == "groq":
        _rate_limit(request)
        _live_budget()
    chaos = ChaosConfig(faults=body.faults) if body.faults is not None else scenario_config(body.scenario)
    ctx = build_context(chaos=chaos, provider=provider, n_workers=body.workers,
                        require_approval=body.require_approval, settings=get_settings())
    run_id = uuid.uuid4().hex[:12]
    rec = RunRecord(run_id, body.question.strip(), body.scenario, [f.model_dump() for f in chaos.faults],
                    ctx.settings.provider, ctx)
    RUNS.add(rec)
    rec.push({"type": "run_start", "ts": time.time(), "question": rec.question, "scenario": rec.scenario,
              "faults": rec.faults, "provider": rec.provider, "workers": ctx.n_workers})
    graph = request.app.state.graph
    rec.task = asyncio.create_task(_execute(rec, runner.start(graph, rec.question, run_id, ctx, rec.push,
                                                              [f"scenario:{body.scenario or 'custom'}"])))
    return {"run_id": run_id}


@app.get("/api/runs")
async def list_runs():
    return [{"id": r.id, "question": r.question, "scenario": r.scenario, "status": r.status,
             "created": r.created} for r in reversed(RUNS.values())]


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str):
    rec = RUNS.get(run_id)
    if not rec:
        raise HTTPException(404, "run not found")
    return rec.public()


@app.get("/api/runs/{run_id}/stream")
async def stream(run_id: str, request: Request):
    rec = RUNS.get(run_id)
    if not rec:
        raise HTTPException(404, "run not found")
    q: asyncio.Queue = asyncio.Queue()
    backlog = list(rec.events)
    rec.subscribers.add(q)

    async def gen():
        try:
            for e in backlog:
                yield {"data": json.dumps(e, default=str)}
            seen = len(backlog)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    e = await asyncio.wait_for(q.get(), timeout=15)
                except TimeoutError:
                    yield {"event": "ping", "data": "{}"}
                    continue
                if e.get("seq", 0) < seen:
                    continue
                yield {"data": json.dumps(e, default=str)}
        finally:
            rec.subscribers.discard(q)

    return EventSourceResponse(gen())


@app.post("/api/runs/{run_id}/resume")
async def resume_run(run_id: str, request: Request):
    """Resume a crashed run. Works after a server restart too: if the run isn't in
    memory, it is rebuilt from the SQLite checkpoint."""
    graph = request.app.state.graph
    rec = RUNS.get(run_id)
    if rec is None:
        snap = await graph.aget_state({"configurable": {"thread_id": run_id}})
        if not snap.values:
            raise HTTPException(404, "no checkpoint for this run")
        ctx = build_context(settings=get_settings())
        rec = RunRecord(run_id, snap.values.get("question", ""), None, [], ctx.settings.provider, ctx,
                        status="crashed")
        RUNS.add(rec)
    if rec.status != "crashed":
        raise HTTPException(409, f"run is {rec.status}, not crashed")
    rec.status = "running"
    rec.task = asyncio.create_task(_execute(rec, runner.resume(graph, run_id, rec.ctx, rec.push)))
    return {"run_id": run_id, "status": "resuming"}


@app.post("/api/runs/{run_id}/approve")
async def approve_run(run_id: str, body: ApproveRequest, request: Request):
    rec = RUNS.get(run_id)
    if not rec:
        raise HTTPException(404, "run not found")
    if rec.status != "awaiting_approval":
        raise HTTPException(409, f"run is {rec.status}")
    rec.status = "running"
    rec.task = asyncio.create_task(_execute(rec, runner.answer_interrupt(request.app.state.graph, run_id,
                                                                         rec.ctx, body.approve, rec.push)))
    return {"run_id": run_id, "approved": body.approve}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)
