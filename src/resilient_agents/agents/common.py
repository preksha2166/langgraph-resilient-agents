from __future__ import annotations

import time

from ..router import CallResult


def usage_row(role: str, res: CallResult, task_id: str | None = None) -> dict:
    return {"role": role, "model": res.model, "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens, "latency_ms": res.latency_ms, "task_id": task_id}


def incidents_from_attempts(attempts: list[dict], *, recovered: bool, handled_by: str) -> list[dict]:
    """Turn the router's attempt log into incident rows: what broke, and what handled it."""
    return [{**a, "recovered": recovered, "handled_by": handled_by} for a in attempts]


def incident(agent: str, kind: str, message: str, *, recovered: bool, handled_by: str,
             task_id: str | None = None, injected: bool = False) -> dict:
    return {"role": agent, "model": None, "attempt": 0, "kind": kind, "message": message[:300],
            "task_id": task_id, "latency_ms": 0, "injected": injected, "ts": time.time(),
            "recovered": recovered, "handled_by": handled_by}


def handled_by(res: CallResult) -> str:
    if not res.attempts:
        return "none"
    kinds = {a["kind"] for a in res.attempts}
    if res.fallbacks:
        return f"fallback to {res.model}"
    if "malformed_output" in kinds:
        return "self-repair retry"
    return "retry with backoff"
