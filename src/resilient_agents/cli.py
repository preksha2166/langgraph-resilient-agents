"""Command line entry point.

    uv run resilient-agents scenarios
    uv run resilient-agents run "Is nuclear cheaper than solar in 2026?" --scenario provider_outage
    uv run resilient-agents run "..." --provider simulated --scenario cascading_failure
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid

from langgraph.checkpoint.memory import InMemorySaver

from . import runner
from .chaos import SCENARIOS, scenario_config
from .context import build_context
from .graph import build_graph
from .telemetry import configure_tracing

C = {"red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m", "blue": "\033[34m", "mag": "\033[35m",
     "dim": "\033[2m", "bold": "\033[1m", "end": "\033[0m"}


def _fmt(e: dict) -> str | None:
    t = e["type"]
    tid = f"[{e['task_id']}] " if e.get("task_id") else ""
    if t == "node_start":
        extra = f" try {e['try_n']}" if e.get("try_n") else ""
        return f"{C['bold']}▶ {e['node']}{C['end']} {tid}{e.get('title', '')}{extra}"
    if t == "plan":
        rows = "\n".join(f"    {x['id']}: {x['title']}" + (f"  (replaces {x['replaces']})" if x.get("replaces") else "")
                         for x in e["tasks"])
        return f"{C['blue']}  plan{' (REPLAN)' if e['replan'] else ''}: {e['strategy']}{C['end']}\n{rows}"
    if t == "chaos":
        return f"{C['mag']}  ⚡ chaos injected: {e['kind']} → {e['target']}{C['end']}"
    if t == "llm_error":
        return f"{C['red']}  ✗ {tid}{e['role']}@{e['model']} attempt {e['attempt']}: {e['kind']}{C['end']}"
    if t == "retry":
        return f"{C['yellow']}  ↻ {tid}retry in {e['delay_s']}s ({e['reason']}){C['end']}"
    if t == "repair":
        return f"{C['yellow']}  🔧 {tid}self-repair: sending parse error back to the model{C['end']}"
    if t == "fallback":
        return f"{C['yellow']}  ⇢ {tid}{e['role']} falls back to {e['to_model']}{C['end']}"
    if t == "circuit_open":
        return f"{C['red']}  ⛔ circuit OPEN for {e['model']} ({e['cooldown_s']}s cooldown){C['end']}"
    if t == "circuit_skip":
        return f"{C['dim']}  ⤼ {tid}skipped {e['model']} (circuit open){C['end']}"
    if t == "throttle":
        return f"{C['dim']}  ⏳ {tid}token bucket: waiting {e['wait_s']}s for {e['model']}{C['end']}"
    if t == "tool_error":
        return f"{C['red']}  ✗ {tid}search failed: {e['message'][:80]}{C['end']}"
    if t == "degraded":
        return f"{C['yellow']}  ◐ degraded: {e['reason']}{C['end']}"
    if t == "worker_done":
        col = {"ok": "green", "degraded": "yellow", "failed": "red"}[e["status"]]
        why = f" ({e['failure_kind']})" if e.get("failure_kind") else ""
        return f"{C[col]}  ■ {tid}worker {e['status']}{why} in {e['latency_ms']}ms via {e.get('model')}{C['end']}"
    if t == "scores":
        return "\n".join(f"  ⚖ [{s['task_id']}] {s['score']}/10 {'on-topic' if s['on_topic'] else 'OFF-TOPIC'}"
                         f" ({s['judge']}) {'' if s['issues'] == 'none' else '- ' + s['issues'][:90]}"
                         for s in e["scores"])
    if t == "decision":
        return f"{C['bold']}  ➜ decision: {e['action'].upper()}{C['end']} - {e['reason']}"
    if t == "crash":
        return f"{C['red']}{C['bold']}💥 CRASH: {e['error']}{C['end']}"
    if t == "resume":
        return f"{C['blue']}{C['bold']}⟲ resuming from last checkpoint{C['end']}"
    if t == "interrupt":
        return f"{C['mag']}⏸ waiting for human approval{C['end']}"
    return None


def _print(e: dict) -> None:
    line = _fmt(e)
    if line:
        print(line, flush=True)


async def _run(args) -> int:
    configure_tracing()
    ctx = build_context(chaos=scenario_config(args.scenario), provider=args.provider, n_workers=args.workers)
    print(f"{C['dim']}provider={ctx.settings.provider} scenario={args.scenario or 'none'} workers={ctx.n_workers}{C['end']}")
    graph = build_graph(InMemorySaver())
    run_id = uuid.uuid4().hex[:12]
    out = await runner.start(graph, args.question, run_id, ctx, _print)
    if out.status == "crashed" and not args.no_resume:
        out = await runner.resume(graph, run_id, ctx, _print)
    if out.status == "awaiting_approval":
        out = await runner.answer_interrupt(graph, run_id, ctx, True, _print)

    print("\n" + "=" * 72)
    print(out.state.get("final_report", "(no report)"))
    print("=" * 72)
    s = runner.summarize(out.state)
    print(f"status={C['bold']}{out.status}{C['end']} calls={s['llm_calls']} tokens={s['tokens_in']}+{s['tokens_out']} "
          f"est_cost=${s['est_cost_usd']} faults={s['faults_total']} (injected {s['faults_injected']}, "
          f"recovered {s['faults_recovered']}) retries={s['worker_retries']} replans={s['replans']} "
          f"time={out.duration_s:.1f}s")
    return 0 if out.status in ("success", "degraded") else 1


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="resilient-agents")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scenarios", help="list chaos scenarios")
    r = sub.add_parser("run", help="run the pipeline once")
    r.add_argument("question")
    r.add_argument("--scenario", choices=list(SCENARIOS), default=None)
    r.add_argument("--provider", choices=["groq", "simulated"], default=None)
    r.add_argument("--workers", type=int, default=None)
    r.add_argument("--no-resume", action="store_true", help="don't auto-resume after a crash")
    args = p.parse_args(argv)

    if args.cmd == "scenarios":
        for s in SCENARIOS.values():
            print(f"{s.id:26} expect={s.expect:9} {s.story}")
        return 0
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
