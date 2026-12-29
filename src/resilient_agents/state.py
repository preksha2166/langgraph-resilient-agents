"""Graph state. Everything in here is plain JSON-able data, so every checkpoint is
portable and a crashed run can resume in a fresh process."""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict


def merge_dicts(left: dict | None, right: dict | None) -> dict:
    """Reducer for keyed results: parallel workers each write their own key, and a
    retry overwrites only the task it re-ran."""
    out = dict(left or {})
    out.update(right or {})
    return out


class GraphState(TypedDict, total=False):
    question: str
    plan_strategy: str
    tasks: list[dict]  # serialized schemas.Task, overwritten by the planner
    results: Annotated[dict[str, dict], merge_dicts]  # task_id -> WorkerResult
    scores: Annotated[dict[str, dict], merge_dicts]  # task_id -> Score (latest try)
    incidents: Annotated[list[dict], operator.add]  # audit trail of every fault + what handled it
    usage: Annotated[list[dict], operator.add]  # token/latency rows per LLM call
    decision: dict  # latest policy decision from the judge
    replans: int
    judge_rounds: int
    final_report: str
    status: str  # success | degraded | failed | rejected


class WorkerInput(TypedDict):
    """Payload of a `Send` to a worker. Workers see only this, not the whole state."""

    question: str
    task: dict
    try_n: int
    feedback: str | None
