"""Judge: scores worker outputs, then hands the scores to the deterministic policy.

- Only outputs it hasn't scored yet are judged; accepted scores are cached across
  rounds, so a retry round doesn't pay to re-judge good work.
- If every judge model is down, a rule-based judge takes over (topical overlap,
  grounding, citations, length). It's cruder but keeps the run alive, and the
  report says which judge was used."""

from __future__ import annotations

import re

from langgraph.runtime import Runtime

from ..context import RunContext
from ..events import emit
from ..policy import decide
from ..resilience import AllModelsFailed, BudgetExceeded
from ..schemas import JudgeOutput, Score
from ..state import GraphState
from .common import handled_by, incident, incidents_from_attempts, usage_row

SYSTEM = """You review worker outputs in a research pipeline. Score SUBSTANCE, not formatting.

For EACH subtask:
- on_topic=false and score 1-2 if the findings do not address the subtask (however fluent they are).
- Check claims against the SOURCE EXCERPTS. A specific number or fact that contradicts the excerpts, or
  appears in none of them, is a hallucination risk: score 3-4.
- Score 6-7 if the findings answer the instructions with claims the excerpts support, even if some
  detail is missing. 8-10 if they are complete, specific and well supported.
- Honestly saying the sources don't cover something is GOOD and is not a defect.
- If an output is marked "search was down", there are no excerpts to check against. Judge it on
  relevance, internal consistency and plausibility instead (max 7). Do not reject it just for being
  unverified; the pipeline already labels it as unverified.
- Do NOT penalise citation style, missing page numbers, report dates or the [n] format.
'issues': one or two concrete, fixable problems (sent back to the worker as feedback), or 'none'."""

_STOP = {"what", "with", "from", "that", "this", "their", "about", "which", "into", "how", "they", "the",
         "and", "for", "are", "does", "explain", "find", "most", "main", "summarise", "summarize"}


def _block(task: dict, r: dict) -> str:
    srcs = "\n".join(f"  [{s['n']}] {s['title'][:80]}: {s['snippet'][:320]}" for s in r.get("sources", [])[:3])
    flag = "" if r.get("grounded") else "\n(NOTE: search was down; findings are from model memory and unverified)"
    return (f"### {task['id']} | {task['title']}\nINSTRUCTIONS: {task['instructions']}\n"
            f"FINDINGS: {r['findings'][:1400]}\nSOURCE EXCERPTS:\n{srcs or '  none'}{flag}")


def _content_words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", s.lower())} - _STOP


def heuristic_score(task: dict, r: dict) -> Score:
    """Rule-based fallback judge."""
    overlap = len(_content_words(task["title"] + " " + task["instructions"] + " " + task["search_query"])
                  & _content_words(r["findings"]))
    on_topic = overlap >= 2
    score = 2
    if on_topic:
        score = 5
        if len(r["findings"]) >= 250:
            score += 1
        if r.get("grounded") and "[" in r["findings"]:
            score += 1
    issues = "none" if score >= 6 else ("Does not address the subtask." if not on_topic
                                        else "Too thin or not grounded in sources.")
    return Score(task_id=task["id"], round=r["round"], score=score, on_topic=on_topic, issues=issues,
                 judge="heuristic")


async def judge_node(state: GraphState, runtime: Runtime[RunContext]) -> dict:
    ctx = runtime.context
    ctx.chaos.maybe_crash_node("judge")  # unhandled on purpose: simulates the process dying here

    tasks = {t["id"]: t for t in state["tasks"] if not t.get("abandoned")}
    results, scores = state.get("results", {}), dict(state.get("scores", {}))
    pending = [tid for tid, r in results.items()
               if tid in tasks and r["status"] != "failed"
               and not (tid in scores and scores[tid]["round"] == r["round"])]
    emit("node_start", node="judge", judging=pending,
         failed=[tid for tid in tasks if results.get(tid, {}).get("status") == "failed"])

    out: dict = {"usage": [], "incidents": [], "scores": {}}
    if pending:
        prompt = "Review these subtask outputs.\n\n" + "\n\n".join(_block(tasks[t], results[t]) for t in pending)
        try:
            res = await ctx.router.call("judge", JudgeOutput, [("system", SYSTEM), ("human", prompt)],
                                        max_tokens=1100)
            out["usage"].append(usage_row("judge", res))
            out["incidents"] += incidents_from_attempts(res.attempts, recovered=True, handled_by=handled_by(res))
            got = {s.task_id: s for s in res.parsed.scores}
            for tid in pending:
                s = got.get(tid)
                if s is None:  # judge skipped one: score it heuristically rather than guess
                    sc = heuristic_score(tasks[tid], results[tid])
                else:
                    sc = Score(task_id=tid, round=results[tid]["round"], score=max(1, min(10, int(s.score))),
                               on_topic=bool(s.on_topic), issues=s.issues.strip() or "none")
                out["scores"][tid] = sc.model_dump()
        except (AllModelsFailed, BudgetExceeded) as e:
            out["incidents"] += incidents_from_attempts(getattr(e, "attempts", []), recovered=True,
                                                        handled_by="heuristic judge")
            out["incidents"].append(incident("judge", e.kind.value, f"LLM judge unavailable: {e}",
                                             recovered=True, handled_by="rule-based fallback judge",
                                             injected="[chaos]" in str(e)))
            emit("degraded", node="judge", reason="all judge models failed; using rule-based judge")
            for tid in pending:
                out["scores"][tid] = heuristic_score(tasks[tid], results[tid]).model_dump()

    # Quality failures are incidents too: the judge is the only line of defence
    # against well-formed but wrong output.
    for tid, sc in out["scores"].items():
        if sc["score"] < ctx.settings.accept_score or not sc["on_topic"]:
            idx = tasks[tid]["index"]
            injected = any(e["kind"] == "poison" and e["target"] in (f"worker:{idx}", "worker:*")
                           for e in ctx.chaos.log)
            out["incidents"].append(incident(
                "judge", "low_quality", f"{tid} scored {sc['score']}/10: {sc['issues']}",
                recovered=False, handled_by="rejected by judge", task_id=tid, injected=injected))

    scores.update(out["scores"])
    d = decide(list(state["tasks"]), results, scores, state.get("replans", 0), ctx.settings)
    emit("scores", scores=[{"task_id": k, **{f: v[f] for f in ("score", "on_topic", "issues", "judge", "round")}}
                           for k, v in out["scores"].items()])
    emit("decision", **d.as_dict())
    out["decision"] = d.as_dict()
    out["judge_rounds"] = state.get("judge_rounds", 0) + 1
    return out
