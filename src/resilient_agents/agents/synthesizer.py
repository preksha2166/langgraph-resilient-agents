"""Synthesizer: writes the final answer from accepted findings only, and states any
gaps. If every synthesis model is down, it stitches the accepted findings together
deterministically, so the user still gets an answer."""

from __future__ import annotations

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from ..context import RunContext
from ..events import emit
from ..resilience import AllModelsFailed, BudgetExceeded
from ..schemas import SynthesisOutput
from ..state import GraphState
from .common import incident, incidents_from_attempts, usage_row

SYSTEM = """You are the synthesis agent. Write the final answer to the user's question using ONLY the
reviewed findings below. Keep the workers' [n] citations but renumber them into one combined
'Sources' list at the end with URLs. If the brief lists gaps or unverified findings, add a short
'Limitations' section that says so honestly. Do not add facts that are not in the findings."""


def _sources_index(tasks: dict, results: dict, accepted: list[str]):
    """Global source numbering across workers."""
    index, mapping = [], {}
    for tid in accepted:
        for s in results[tid].get("sources", []):
            key = s["url"]
            if key not in mapping:
                mapping[key] = len(index) + 1
                index.append(s)
    return index, mapping


def _brief(question: str, tasks: dict, results: dict, decision: dict) -> str:
    parts = [f"QUESTION: {question}\n"]
    for tid in decision["accepted"]:
        r = results[tid]
        srcs = "\n".join(f"  [{s['n']}] {s['title']} - {s['url']}" for s in r.get("sources", []))
        flag = " (UNVERIFIED: no sources)" if not r.get("grounded") else ""
        parts.append(f"### {tid} | {tasks[tid]['title']}{flag}\n{r['findings']}\nSources:\n{srcs}")
    gaps = decision.get("dropped", [])
    if gaps:
        parts.append("GAPS (could not be researched reliably): " + "; ".join(tasks[g]["title"] for g in gaps))
    return "\n\n".join(parts)


def _stitch(question: str, tasks: dict, results: dict, decision: dict) -> str:
    index, mapping = _sources_index(tasks, results, decision["accepted"])
    lines = [f"## {question}\n", "_The synthesis model was unavailable, so the reviewed findings are shown as-is._\n"]
    for tid in decision["accepted"]:
        r = results[tid]
        text = r["findings"]
        for s in r.get("sources", []):
            text = text.replace(f"[{s['n']}]", f"[{mapping[s['url']]}]")
        lines.append(f"### {tasks[tid]['title']}\n{text}\n")
    if decision.get("dropped"):
        lines.append("### Limitations\nNot covered: " + ", ".join(tasks[g]["title"] for g in decision["dropped"]))
    if index:
        lines.append("### Sources\n" + "\n".join(f"{i}. [{s['title']}]({s['url']})" for i, s in enumerate(index, 1)))
    return "\n".join(lines)


async def human_gate_node(state: GraphState, runtime: Runtime[RunContext]) -> dict:
    """Human-in-the-loop: pause a degraded run until a person approves shipping it."""
    d = state["decision"]
    emit("node_start", node="human_gate")
    answer = interrupt({"reason": d["reason"], "dropped": d["dropped"], "accepted": d["accepted"]})
    approved = bool(answer.get("approve")) if isinstance(answer, dict) else bool(answer)
    emit("human_decision", approved=approved)
    if approved:
        return {}
    return {"status": "rejected", "final_report": "_A reviewer declined to ship this partial answer._"}


async def synthesizer_node(state: GraphState, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    d = state["decision"]
    tasks = {t["id"]: t for t in state["tasks"]}
    results = state["results"]
    emit("node_start", node="synthesizer", accepted=d["accepted"], dropped=d["dropped"])

    if d["action"] == "fail" or not d["accepted"]:
        failed = [f"- **{t['title']}**: {results.get(tid, {}).get('degraded_reason') or 'no result'}"
                  for tid, t in tasks.items() if not t.get("abandoned")]
        report = ("## Could not answer reliably\n\nEvery research path failed, so this run returns no answer "
                  "rather than a made-up one.\n\n" + "\n".join(failed))
        emit("final", status="failed")
        return {"final_report": report, "status": "failed"}

    status = "degraded" if d["action"] == "degrade" else "success"
    out: dict = {"usage": [], "incidents": [], "status": status}
    try:
        res = await ctx.router.call("synthesizer", SynthesisOutput,
                                    [("system", SYSTEM), ("human", _brief(state["question"], tasks, results, d))],
                                    max_tokens=1600)
        out["usage"].append(usage_row("synthesizer", res))
        out["incidents"] += incidents_from_attempts(res.attempts, recovered=True,
                                                    handled_by="fallback" if res.fallbacks else "retry")
        out["final_report"] = res.parsed.report_markdown.strip()
    except (AllModelsFailed, BudgetExceeded) as e:
        out["incidents"] += incidents_from_attempts(getattr(e, "attempts", []), recovered=True,
                                                    handled_by="deterministic stitch")
        out["incidents"].append(incident("synthesizer", e.kind.value, f"synthesis unavailable: {e}",
                                         recovered=True, handled_by="deterministic stitched report",
                                         injected="[chaos]" in str(e)))
        emit("degraded", node="synthesizer", reason="synthesis models failed; stitching findings")
        out["final_report"] = _stitch(state["question"], tasks, results, d)

    emit("final", status=status)
    return out
