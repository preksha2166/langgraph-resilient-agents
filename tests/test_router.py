import pytest

from resilient_agents.chaos import ChaosConfig, ChaosInjector, Fault
from resilient_agents.config import get_settings
from resilient_agents.providers import Completion
from resilient_agents.resilience import AllModelsFailed, BudgetExceeded, FailureKind, LLMCallError
from resilient_agents.router import ModelRouter
from resilient_agents.schemas import PlanOutput

PLAN = PlanOutput(strategy="s", tasks=[{"title": "a", "instructions": "b", "search_query": "c"}])
MSGS = [("system", "sys"), ("human", "QUESTION: q")]


class Scripted:
    """Provider whose responses are scripted per model: a list of exceptions /
    'bad' (schema failure) / 'ok'."""

    name = "scripted"

    def __init__(self, script: dict[str, list]):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, list]] = []

    async def complete(self, model, messages, schema, max_tokens, timeout):
        self.calls.append((model, messages))
        step = self.script.get(model, ["ok"]).pop(0) if self.script.get(model) else "ok"
        if isinstance(step, Exception):
            raise step
        if step == "bad":
            return Completion(None, "{oops", 10, 5, parse_error="Expecting value")
        return Completion(PLAN, PLAN.model_dump_json(), 100, 50)


def settings(**kw):
    s = get_settings(backoff_base_s=0.001, backoff_max_s=0.002, attempts_per_model=2, breaker_threshold=2,
                     tokens_per_minute=10_000_000, **kw)
    s.chains = {"planner": ["m1", "m2", "m3"]}
    return s


def err(kind):
    return LLMCallError(kind.value, kind=kind)


async def test_first_try_success():
    p = Scripted({})
    r = await ModelRouter(p, settings()).call("planner", PlanOutput, MSGS)
    assert r.model == "m1" and r.attempts == [] and r.fallbacks == []


async def test_malformed_output_triggers_self_repair_with_error_in_prompt():
    p = Scripted({"m1": ["bad", "ok"]})
    r = await ModelRouter(p, settings()).call("planner", PlanOutput, MSGS)
    assert r.model == "m1"
    assert r.attempts[0]["kind"] == "malformed_output"
    repair_msgs = p.calls[1][1]
    assert len(repair_msgs) == len(MSGS) + 1 and "rejected" in repair_msgs[-1][1]


async def test_server_errors_fall_back_and_open_breaker():
    p = Scripted({"m1": [err(FailureKind.SERVER_ERROR)] * 5})
    router = ModelRouter(p, settings())
    r = await router.call("planner", PlanOutput, MSGS)
    assert r.model == "m2" and r.fallbacks == ["m2"]
    assert router.breaker("m1").state.value == "open"
    # Next call skips m1 without touching the network.
    n_before = len(p.calls)
    r2 = await router.call("planner", PlanOutput, MSGS)
    assert r2.model == "m2"
    assert [m for m, _ in p.calls[n_before:]] == ["m2"]
    assert r2.attempts[0]["kind"] == "circuit_open"


async def test_bad_request_skips_straight_to_next_model():
    p = Scripted({"m1": [err(FailureKind.REQUEST_TOO_LARGE)]})
    r = await ModelRouter(p, settings()).call("planner", PlanOutput, MSGS)
    assert r.model == "m2" and len(r.attempts) == 1


async def test_auth_error_aborts_whole_chain():
    p = Scripted({"m1": [err(FailureKind.AUTH)]})
    with pytest.raises(AllModelsFailed):
        await ModelRouter(p, settings()).call("planner", PlanOutput, MSGS)
    assert [m for m, _ in p.calls] == ["m1"]


async def test_all_models_failing_raises_with_full_audit_trail():
    boom = [err(FailureKind.TIMEOUT)] * 2
    p = Scripted({"m1": boom, "m2": list(boom), "m3": list(boom)})
    with pytest.raises(AllModelsFailed) as ei:
        await ModelRouter(p, settings()).call("planner", PlanOutput, MSGS)
    assert len(ei.value.attempts) == 6
    assert {a["model"] for a in ei.value.attempts} == {"m1", "m2", "m3"}


async def test_budget_guardrail():
    router = ModelRouter(Scripted({}), settings(run_token_budget=500))
    with pytest.raises(BudgetExceeded):
        await router.call("planner", PlanOutput, MSGS, max_tokens=1000)


async def test_chaos_faults_use_the_same_recovery_path():
    chaos = ChaosInjector(ChaosConfig(faults=[Fault(target="model:m1", kind="outage", times=-1)]))
    p = Scripted({})
    router = ModelRouter(p, settings(), chaos)
    r = await router.call("planner", PlanOutput, MSGS)
    assert r.model == "m2"
    assert all(a["injected"] for a in r.attempts)
    assert [m for m, _ in p.calls] == ["m2"]  # chaos short-circuits before the provider
