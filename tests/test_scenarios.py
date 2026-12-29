"""End-to-end: every chaos scenario through the real graph (simulated LLM)."""

import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from resilient_agents import runner
from resilient_agents.chaos import SCENARIOS
from resilient_agents.graph import build_graph

from .conftest import QUESTION, make_ctx


async def run(scenario, **kw):
    ctx = make_ctx(scenario, **kw)
    graph = build_graph(InMemorySaver())
    events: list[dict] = []
    rid = uuid.uuid4().hex
    out = await runner.start(graph, QUESTION, rid, ctx, events.append)
    if out.status == "crashed":
        out = await runner.resume(graph, rid, ctx, events.append)
    return out, events, ctx


@pytest.mark.parametrize("scenario_id", list(SCENARIOS))
async def test_scenario_reaches_expected_outcome(scenario_id):
    out, events, _ = await run(scenario_id)
    assert out.status == SCENARIOS[scenario_id].expect, [e for e in events if e["type"] == "decision"]
    assert out.state["final_report"]
    s = runner.summarize(out.state)
    if SCENARIOS[scenario_id].faults and scenario_id != "crash_and_resume":
        assert s["faults_total"] > 0


async def test_provider_outage_opens_circuit_and_falls_back():
    out, events, ctx = await run("provider_outage")
    types = [e["type"] for e in events]
    assert "circuit_open" in types and "circuit_skip" in types
    assert all(r["model"] != "openai/gpt-oss-20b" for r in out.state["results"].values())


async def test_dead_worker_is_replanned_around():
    out, events, _ = await run("dead_worker")
    tasks = {t["id"]: t for t in out.state["tasks"]}
    assert tasks["t2"]["abandoned"] is True
    assert any(t.get("replaces") == "t2" for t in tasks.values())
    assert out.state["replans"] == 1


async def test_hallucination_caught_by_judge_and_fixed_on_retry():
    out, events, _ = await run("hallucinating_worker")
    first = [s for e in events if e["type"] == "scores" for s in e["scores"] if s["task_id"] == "t1"]
    assert first[0]["on_topic"] is False and first[-1]["on_topic"] is True
    assert out.state["results"]["t1"]["round"] == 2


async def test_unfixable_worker_is_dropped_and_disclosed():
    out, _, _ = await run("persistent_hallucination")
    assert out.state["decision"]["dropped"] == ["t3"]
    assert "t3" not in out.state["decision"]["accepted"]


async def test_judge_down_uses_rule_based_judge():
    out, _, _ = await run("judge_down")
    assert {s["judge"] for s in out.state["scores"].values()} == {"heuristic"}


async def test_search_outage_marks_results_ungrounded():
    out, _, _ = await run("search_outage")
    assert all(not r["grounded"] for r in out.state["results"].values())


async def test_crash_resume_does_not_rerun_workers():
    ctx = make_ctx("crash_and_resume")
    graph = build_graph(InMemorySaver())
    rid = uuid.uuid4().hex
    first: list[dict] = []
    out = await runner.start(graph, QUESTION, rid, ctx, first.append)
    assert out.status == "crashed"
    assert len(out.state["results"]) == ctx.n_workers  # worker results survived in the checkpoint
    calls_before = len(ctx.router.usage)

    second: list[dict] = []
    out2 = await runner.resume(graph, rid, ctx, second.append)
    assert out2.status == "success"
    assert not [e for e in second if e["type"] == "node_start" and e["node"] == "worker"]
    roles_after = {u.role for u in ctx.router.usage[calls_before:]}
    assert roles_after == {"judge", "synthesizer"}


async def test_human_gate_pauses_degraded_run_until_approved():
    ctx = make_ctx("persistent_hallucination", require_approval=True)
    graph = build_graph(InMemorySaver())
    rid = uuid.uuid4().hex
    ev: list[dict] = []
    out = await runner.start(graph, QUESTION, rid, ctx, ev.append)
    assert out.status == "awaiting_approval"
    assert "final_report" not in out.state
    out2 = await runner.answer_interrupt(graph, rid, ctx, True, ev.append)
    assert out2.status == "degraded" and out2.state["final_report"]


async def test_human_can_reject():
    ctx = make_ctx("persistent_hallucination", require_approval=True)
    graph = build_graph(InMemorySaver())
    rid = uuid.uuid4().hex
    await runner.start(graph, QUESTION, rid, ctx, lambda e: None)
    out = await runner.answer_interrupt(graph, rid, ctx, False, lambda e: None)
    assert out.status == "rejected"


async def test_total_failure_reports_honestly():
    from resilient_agents.chaos import ChaosConfig, Fault

    chaos = ChaosConfig(faults=[Fault(target="worker:*", kind="crash", times=-1)])
    ctx = make_ctx(chaos=chaos)
    out = await runner.start(build_graph(InMemorySaver()), QUESTION, uuid.uuid4().hex, ctx, lambda e: None)
    assert out.status == "failed"
    assert "Could not answer" in out.state["final_report"]


async def test_planner_down_uses_fallback_plan():
    from resilient_agents.chaos import ChaosConfig, Fault

    ctx = make_ctx(chaos=ChaosConfig(faults=[Fault(target="planner", kind="server_error", times=-1)]))
    out = await runner.start(build_graph(InMemorySaver()), QUESTION, uuid.uuid4().hex, ctx, lambda e: None)
    assert out.status in ("success", "degraded")
    assert len(out.state["tasks"]) == 1 and "(fallback)" in out.state["tasks"][0]["title"]
