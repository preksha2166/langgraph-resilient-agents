"""Chaos engineering for agents.

A `Fault` says *where* to inject (target), *what* goes wrong (kind) and *how many
times* (times; -1 means always). Targets:

    planner | judge | synthesizer            the agent's LLM calls
    worker:<n> | worker:*                    worker n (1-based) or every worker
    search | search:<n>                      the web-search tool, for all workers or worker n
    model:<model-id>                         every call to that model, from any role (provider outage)
    node:<name>                              an unhandled crash of that whole graph node (tests checkpoint resume)

Faults are injected at the same seam a real failure would come through: they raise
the same exception types the Groq adapter raises, so the recovery code can't tell
them apart from real faults. The only exception is `poison`, which returns a
well-formed but wrong answer that only the judge can catch.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from .resilience import AgentCrash, FailureKind, LLMCallError, ToolError

FaultKind = Literal[
    "timeout",  # call hangs past its deadline
    "rate_limit",  # 429 with Retry-After
    "server_error",  # 503
    "malformed",  # model returns invalid JSON
    "poison",  # model returns valid but wrong / off-topic content (worker only)
    "crash",  # agent code raises before calling the model
    "outage",  # alias of server_error, used with model:<id>
    "tool_outage",  # search API is down
    "hard_crash",  # node raises an unhandled exception (process-crash simulation)
]


class Fault(BaseModel):
    target: str
    kind: FaultKind
    times: int = Field(default=1, description="How many calls to sabotage; -1 = every call")


class ChaosConfig(BaseModel):
    faults: list[Fault] = Field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return bool(self.faults)


@dataclass
class _Live:
    fault: Fault
    fired: int = 0

    def armed(self) -> bool:
        return self.fault.times < 0 or self.fired < self.fault.times


@dataclass
class ChaosInjector:
    config: ChaosConfig = field(default_factory=ChaosConfig)
    on_inject: callable = None  # callback(dict) so the UI can draw a lightning bolt
    simulated_hang_s: float = 1.5

    def __post_init__(self):
        self._live = [_Live(f) for f in self.config.faults]
        self.log: list[dict] = []

    # ---------------------------------------------------------------- matching
    def _take(self, targets: list[str], kinds: set[str], **info) -> Fault | None:
        for live in self._live:
            if live.fault.target in targets and live.fault.kind in kinds and live.armed():
                live.fired += 1
                entry = {"target": live.fault.target, "kind": live.fault.kind, "n": live.fired, **info}
                self.log.append(entry)
                if self.on_inject:
                    self.on_inject(entry)
                return live.fault
        return None

    @staticmethod
    def _role_targets(role: str, task_index: int | None) -> list[str]:
        if role == "worker":
            return [f"worker:{task_index}", "worker:*"]
        return [role]

    # ------------------------------------------------------------- injection
    async def before_llm(self, role: str, task_index: int | None, model: str) -> str | None:
        """Called by the router right before a model call. May raise; may return
        'malformed' so the router hands back a corrupted payload."""
        targets = self._role_targets(role, task_index) + [f"model:{model}"]
        f = self._take(targets, {"timeout", "rate_limit", "server_error", "outage", "malformed"},
                       role=role, task_index=task_index, model=model)
        if f is None:
            return None
        if f.kind == "timeout":
            await asyncio.sleep(self.simulated_hang_s)
            raise LLMCallError(f"[chaos] {model} hung past its deadline", kind=FailureKind.TIMEOUT)
        if f.kind == "rate_limit":
            raise LLMCallError(f"[chaos] 429 Too Many Requests from {model}", kind=FailureKind.RATE_LIMIT,
                               retry_after=1.0)
        if f.kind in ("server_error", "outage"):
            raise LLMCallError(f"[chaos] 503 Service Unavailable from {model}", kind=FailureKind.SERVER_ERROR)
        return "malformed"

    def maybe_crash_agent(self, role: str, task_index: int | None) -> None:
        if self._take(self._role_targets(role, task_index), {"crash"}, role=role, task_index=task_index):
            who = f"worker {task_index}" if role == "worker" else role
            raise AgentCrash(f"[chaos] {who} crashed (unhandled exception in agent code)")

    def should_poison(self, task_index: int) -> bool:
        return self._take([f"worker:{task_index}", "worker:*"], {"poison"}, role="worker",
                          task_index=task_index) is not None

    def before_search(self, task_index: int) -> None:
        if self._take(["search", f"search:{task_index}"], {"tool_outage"}, role="search", task_index=task_index):
            raise ToolError("[chaos] search API returned 502 Bad Gateway")

    def maybe_crash_node(self, node: str) -> None:
        if self._take([f"node:{node}"], {"hard_crash"}, role=node):
            raise RuntimeError(f"[chaos] process crashed inside '{node}' node")


# ------------------------------------------------------------------ scenarios


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    story: str
    faults: tuple[Fault, ...]
    expect: str  # what a correct system should do, shown in the UI and checked by evals


def _f(target: str, kind: str, times: int = 1) -> Fault:
    return Fault(target=target, kind=kind, times=times)


SCENARIOS: dict[str, Scenario] = {
    s.id: s
    for s in [
        Scenario("happy_path", "Happy path", "No faults. Baseline for latency, tokens and quality.", (),
                 "success"),
        Scenario("flaky_worker", "Flaky worker",
                 "Worker 1's model hangs twice in a row. Per-call timeout + backoff retries, then fallback.",
                 (_f("worker:1", "timeout", 2),), "success"),
        Scenario("rate_limit_storm", "Rate-limit storm",
                 "Every worker gets a 429 on its first call. Retry-After is honoured and the shared token bucket is drained.",
                 (_f("worker:*", "rate_limit", 3),), "success"),
        Scenario("provider_outage", "Provider outage",
                 "The worker model is down for every caller. After 3 failures its circuit opens and later calls skip it instantly, without waiting for timeouts.",
                 (_f("model:openai/gpt-oss-20b", "outage", -1),), "success"),
        Scenario("malformed_output", "Malformed JSON",
                 "Worker 2 returns broken JSON. The router re-asks with the parse error attached (self-repair).",
                 (_f("worker:2", "malformed", 1),), "success"),
        Scenario("hallucinating_worker", "Hallucinating worker",
                 "Worker 1 returns confident, well-formed, off-topic text. Only the judge can catch this; it scores it low and sends it back with feedback.",
                 (_f("worker:1", "poison", 1),), "success"),
        Scenario("dead_worker", "Dead worker",
                 "Worker 2 crashes on every attempt. Retries can't save it, so the planner re-plans around it with a new subtask.",
                 (_f("worker:2", "crash", -1),), "success"),
        Scenario("persistent_hallucination", "Unfixable worker",
                 "Worker 3 keeps returning off-topic text. After the retry budget the judge drops it and the answer ships as DEGRADED with the gap stated, not hidden.",
                 (_f("worker:3", "poison", -1),), "degraded"),
        Scenario("search_outage", "Search API down",
                 "Tavily is down for the whole run. Workers answer from model knowledge, are marked ungrounded, and the report says so.",
                 (_f("search", "tool_outage", -1),), "degraded"),
        Scenario("judge_down", "Judge down",
                 "Every judge model fails. A deterministic rule-based judge takes over so the run still finishes.",
                 (_f("judge", "server_error", -1),), "success"),
        Scenario("crash_and_resume", "Crash + resume",
                 "The process dies inside the judge after all workers finished. Resuming from the SQLite checkpoint re-runs only the judge, not the paid worker calls.",
                 (_f("node:judge", "hard_crash", 1),), "success"),
        Scenario("cascading_failure", "Cascading failure",
                 "Several faults at once: an outage on the primary worker model, a dead worker, a 429 on the planner and a hallucination. Shows that the recovery paths work together.",
                 (_f("model:openai/gpt-oss-20b", "outage", -1), _f("worker:2", "crash", -1),
                  _f("planner", "rate_limit", 1), _f("worker:3", "poison", 1)), "success"),
    ]
}


def scenario_config(scenario_id: str | None) -> ChaosConfig:
    if not scenario_id:
        return ChaosConfig()
    return ChaosConfig(faults=list(SCENARIOS[scenario_id].faults))
