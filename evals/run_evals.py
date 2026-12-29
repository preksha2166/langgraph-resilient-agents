"""Chaos eval matrix: every scenario x every question, in two configurations.

  resilient   the full system
  naive       the same graph with the safety nets removed: one attempt per call, no model
              fallback, no judge-driven retry, no re-plan, no checkpoint resume

    uv run python evals/run_evals.py --provider simulated            # deterministic, free
    uv run python evals/run_evals.py --provider groq --modes resilient  # real models

Writes evals/results_<provider>.json and a Markdown table to evals/RESULTS_<provider>.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from resilient_agents import runner  # noqa: E402
from resilient_agents.chaos import SCENARIOS, scenario_config  # noqa: E402
from resilient_agents.config import get_settings  # noqa: E402
from resilient_agents.context import build_context  # noqa: E402
from resilient_agents.graph import build_graph  # noqa: E402
from resilient_agents.telemetry import configure_tracing  # noqa: E402

QUESTIONS = [
    "Is nuclear power cheaper than utility-scale solar in 2026, once storage is included?",
    "How do LangGraph, CrewAI and AutoGen differ for building production multi-agent systems?",
]
OK = {"success", "degraded"}
HERE = Path(__file__).parent


def settings_for(mode: str, provider: str):
    s = get_settings(provider=provider)
    if mode == "naive":
        s.attempts_per_model = 1
        s.chains = {k: v[:1] for k, v in s.chains.items()}
        s.max_rounds = 1
        s.max_replans = 0
    return s


async def one(scenario: str, question: str, mode: str, provider: str) -> dict:
    ctx = build_context(chaos=scenario_config(scenario), provider=provider, settings=settings_for(mode, provider))
    if provider == "simulated":
        ctx.chaos.simulated_hang_s = 0.01
    graph = build_graph(InMemorySaver())
    rid = uuid.uuid4().hex
    t0 = time.perf_counter()
    out = await runner.start(graph, question, rid, ctx, lambda e: None, tags=["eval", mode])
    resumed = False
    if out.status == "crashed" and mode == "resilient":
        out = await runner.resume(graph, rid, ctx, lambda e: None)
        resumed = True
    s = runner.summarize(out.state) if out.state else {}
    scores = [v["score"] for v in out.state.get("scores", {}).values()] if out.state else []
    crash = 1 if (resumed or out.status == "crashed") else 0  # crashes happen outside graph state
    return {
        "scenario": scenario, "question": question[:60], "mode": mode, "provider": provider,
        "status": out.status, "expected": SCENARIOS[scenario].expect,
        "answered": out.status in OK, "met_expectation": out.status == SCENARIOS[scenario].expect,
        "resumed": resumed, "seconds": round(time.perf_counter() - t0, 1),
        "llm_calls": s.get("llm_calls", 0), "tokens": s.get("tokens_in", 0) + s.get("tokens_out", 0),
        "cost": s.get("est_cost_usd", 0.0), "faults": s.get("faults_total", 0) + crash,
        "recovered": s.get("faults_recovered", 0) + (1 if resumed else 0), "retries": s.get("worker_retries", 0),
        "fallbacks": s.get("fallbacks_used", 0), "replans": s.get("replans", 0),
        "mean_score": round(sum(scores) / len(scores), 1) if scores else None,
        "dropped": len(s.get("dropped", [])),
    }


def table(rows: list[dict], provider: str) -> str:
    modes = sorted({r["mode"] for r in rows}, key=lambda m: m != "resilient")
    lines = [f"# Chaos eval results ({provider})\n",
             f"{len(rows)} runs · {len(QUESTIONS)} questions × {len(SCENARIOS)} scenarios × {len(modes)} mode(s). "
             "`answered` = success or degraded (an honest partial answer).\n"]
    lines.append("| mode | answered | met expected outcome | mean judge score | mean latency | mean tokens | total est. cost |")
    lines.append("|---|---|---|---|---|---|---|")
    for m in modes:
        rs = [r for r in rows if r["mode"] == m]
        ms = [r["mean_score"] for r in rs if r["mean_score"] is not None]
        lines.append(f"| **{m}** | {sum(r['answered'] for r in rs)}/{len(rs)} | {sum(r['met_expectation'] for r in rs)}/{len(rs)} | "
                     f"{sum(ms) / len(ms):.1f} | {sum(r['seconds'] for r in rs) / len(rs):.1f}s | "
                     f"{sum(r['tokens'] for r in rs) / len(rs):,.0f} | ${sum(r['cost'] for r in rs):.4f} |")
    lines.append("\n## Per scenario\n")
    hdr = "| scenario | expected | " + " | ".join(f"{m} outcome" for m in modes) + " | faults (recovered) | retries | fallbacks | replans |"
    lines += [hdr, "|" + "---|" * (hdr.count("|") - 1)]
    for sid in SCENARIOS:
        cells = []
        for m in modes:
            rs = [r for r in rows if r["scenario"] == sid and r["mode"] == m]
            cells.append(", ".join(r["status"] + (" ⟲" if r["resumed"] else "") for r in rs))
        rs = [r for r in rows if r["scenario"] == sid and r["mode"] == modes[0]]
        lines.append(f"| {sid} | {SCENARIOS[sid].expect} | " + " | ".join(cells) +
                     f" | {sum(r['faults'] for r in rs)} ({sum(r['recovered'] for r in rs)}) | "
                     f"{sum(r['retries'] for r in rs)} | {sum(r['fallbacks'] for r in rs)} | {sum(r['replans'] for r in rs)} |")
    lines.append("\n⟲ = crashed, then resumed from the SQLite checkpoint. Fault/retry columns are for the first mode listed.")
    return "\n".join(lines) + "\n"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="simulated", choices=["simulated", "groq"])
    ap.add_argument("--modes", default="resilient,naive")
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--questions", type=int, default=len(QUESTIONS))
    ap.add_argument("--assert-resilient", action="store_true",
                    help="exit 1 unless every resilient run meets its expected outcome (used in CI)")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    configure_tracing()
    rows = []
    for mode in args.modes.split(","):
        for sid in args.scenarios.split(","):
            for q in QUESTIONS[: args.questions]:
                r = await one(sid, q, mode, args.provider)
                rows.append(r)
                print(f"{mode:9} {sid:26} {r['status']:9} (expect {r['expected']}) {r['seconds']:5}s "
                      f"faults={r['faults']} rec={r['recovered']} score={r['mean_score']}", flush=True)
    (HERE / f"results_{args.provider}.json").write_text(json.dumps(rows, indent=2))
    (HERE / f"RESULTS_{args.provider}.md").write_text(table(rows, args.provider), encoding="utf-8")
    print(table(rows, args.provider))
    if args.assert_resilient:
        bad = [r for r in rows if r["mode"] == "resilient" and not r["met_expectation"]]
        if bad:
            print("RESILIENCE REGRESSION:", [(r["scenario"], r["status"]) for r in bad])
            sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
