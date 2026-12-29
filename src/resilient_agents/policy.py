"""Deterministic control policy.

The judge LLM only *scores*. Whether to retry, re-plan, drop or ship is decided
here, in plain code, so an LLM can never talk the graph into an infinite loop,
and so every routing decision can be unit-tested and explained."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from .config import Settings
from .resilience import FailureKind

Action = Literal["accept", "retry", "replan", "degrade", "fail"]

# Failures that are pointless to retry on the same task.
NON_RETRYABLE = {FailureKind.BUDGET_EXCEEDED.value}


@dataclass
class Decision:
    action: Action
    retry: list[str] = field(default_factory=list)
    replan: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)
    feedback: dict[str, str] = field(default_factory=dict)
    reason: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def is_usable(result: dict | None, score: dict | None, settings: Settings) -> bool:
    if not result or result["status"] == "failed" or not score:
        return False
    return score["round"] == result["round"] and score["on_topic"] and score["score"] >= settings.accept_score


def decide(tasks: list[dict], results: dict, scores: dict, replans: int, settings: Settings) -> Decision:
    d = Decision(action="accept")
    active = [t for t in tasks if not t.get("abandoned")]

    for t in active:
        tid = t["id"]
        r, s = results.get(tid), scores.get(tid)
        if is_usable(r, s, settings):
            d.accepted.append(tid)
            continue

        tries = r["round"] if r else 0
        failed_hard = r is None or r["status"] == "failed"
        if r and r.get("failure_kind") in NON_RETRYABLE:
            d.dropped.append(tid)
            continue
        if tries < settings.max_rounds:
            d.retry.append(tid)
            if s and not failed_hard:
                d.feedback[tid] = f"Score {s['score']}/10. {s['issues']}"
            elif r:
                d.feedback[tid] = f"Previous attempt failed ({r.get('failure_kind')}). Keep the answer focused."
        elif failed_hard and replans < settings.max_replans:
            d.replan.append(tid)
        else:
            d.dropped.append(tid)

    degraded_inputs = any(results.get(t)["status"] == "degraded" for t in d.accepted)
    if d.retry:
        d.action = "retry"
        d.reason = f"retrying {len(d.retry)} task(s): " + ", ".join(d.retry)
    elif d.replan:
        d.action = "replan"
        d.reason = f"{len(d.replan)} task(s) failed every retry; asking the planner to route around them"
    elif not d.accepted:
        d.action = "fail"
        d.reason = "no usable worker output survived; reporting failure instead of guessing"
    elif d.dropped or degraded_inputs:
        d.action = "degrade"
        parts = []
        if d.dropped:
            parts.append(f"dropped {', '.join(d.dropped)}")
        if degraded_inputs:
            parts.append("some findings are ungrounded")
        d.reason = "shipping a partial answer: " + "; ".join(parts)
    else:
        d.reason = f"all {len(d.accepted)} task(s) passed review"
    return d
