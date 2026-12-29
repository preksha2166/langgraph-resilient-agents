from resilient_agents.config import get_settings
from resilient_agents.policy import decide

S = get_settings(max_rounds=2, max_replans=1, accept_score=6)


def task(i, **kw):
    return {"id": f"t{i}", "index": i, "title": f"task {i}", "instructions": "x", "search_query": "q", **kw}


def res(tid, status="ok", rnd=1, kind=None):
    return {"task_id": tid, "status": status, "round": rnd, "failure_kind": kind}


def score(tid, s, rnd=1, on_topic=True):
    return {"task_id": tid, "round": rnd, "score": s, "on_topic": on_topic, "issues": "too vague"}


def test_all_good_accepts():
    d = decide([task(1), task(2)], {"t1": res("t1"), "t2": res("t2")},
               {"t1": score("t1", 8), "t2": score("t2", 7)}, 0, S)
    assert d.action == "accept" and d.accepted == ["t1", "t2"]


def test_low_score_retries_with_feedback():
    d = decide([task(1)], {"t1": res("t1")}, {"t1": score("t1", 3)}, 0, S)
    assert d.action == "retry" and d.retry == ["t1"]
    assert "too vague" in d.feedback["t1"]


def test_off_topic_is_never_accepted_even_with_high_score():
    d = decide([task(1)], {"t1": res("t1")}, {"t1": score("t1", 9, on_topic=False)}, 0, S)
    assert d.action == "retry"


def test_hard_failure_after_retries_triggers_replan_once():
    tasks = [task(1), task(2)]
    results = {"t1": res("t1"), "t2": res("t2", "failed", rnd=2, kind="agent_crash")}
    d = decide(tasks, results, {"t1": score("t1", 8)}, 0, S)
    assert d.action == "replan" and d.replan == ["t2"]
    d2 = decide(tasks, results, {"t1": score("t1", 8)}, 1, S)  # replan budget spent
    assert d2.action == "degrade" and d2.dropped == ["t2"]


def test_low_quality_after_retries_is_dropped_not_replanned():
    d = decide([task(1), task(2)], {"t1": res("t1"), "t2": res("t2", rnd=2)},
               {"t1": score("t1", 8), "t2": score("t2", 2, rnd=2)}, 0, S)
    assert d.action == "degrade" and d.dropped == ["t2"]


def test_nothing_usable_fails_honestly():
    d = decide([task(1)], {"t1": res("t1", "failed", rnd=2, kind="server_error")}, {}, 1, S)
    assert d.action == "fail"


def test_ungrounded_but_good_is_degraded():
    d = decide([task(1)], {"t1": res("t1", "degraded")}, {"t1": score("t1", 7)}, 0, S)
    assert d.action == "degrade" and d.accepted == ["t1"]


def test_budget_exhaustion_is_not_retried():
    d = decide([task(1), task(2)], {"t1": res("t1"), "t2": res("t2", "failed", kind="budget_exceeded")},
               {"t1": score("t1", 8)}, 0, S)
    assert d.dropped == ["t2"] and d.action == "degrade"


def test_abandoned_tasks_are_ignored():
    d = decide([task(1, abandoned=True), task(2)], {"t2": res("t2")}, {"t2": score("t2", 8)}, 1, S)
    assert d.action == "accept" and d.accepted == ["t2"]


def test_stale_score_from_previous_round_does_not_count():
    d = decide([task(1)], {"t1": res("t1", rnd=2)}, {"t1": score("t1", 9, rnd=1)}, 0, S)
    assert d.action != "accept"
