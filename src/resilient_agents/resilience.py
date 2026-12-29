"""Resilience primitives: a failure taxonomy, circuit breakers, a token-bucket rate
limiter and backoff. They don't depend on LangGraph or on any LLM SDK, so each one
can be unit-tested on its own."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from enum import StrEnum


class FailureKind(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    QUOTA_EXHAUSTED = "quota_exhausted"  # daily request/token quota: retrying is pointless until reset
    SERVER_ERROR = "server_error"
    CONNECTION = "connection"
    MALFORMED_OUTPUT = "malformed_output"
    REQUEST_TOO_LARGE = "request_too_large"
    BAD_REQUEST = "bad_request"
    AUTH = "auth"
    CIRCUIT_OPEN = "circuit_open"
    AGENT_CRASH = "agent_crash"
    TOOL_ERROR = "tool_error"
    LOW_QUALITY = "low_quality"
    BUDGET_EXCEEDED = "budget_exceeded"
    DEADLINE = "deadline"
    UNKNOWN = "unknown"


# Worth retrying against the *same* model after a backoff.
RETRYABLE_SAME_MODEL = {
    FailureKind.TIMEOUT,
    FailureKind.RATE_LIMIT,
    FailureKind.SERVER_ERROR,
    FailureKind.CONNECTION,
    FailureKind.MALFORMED_OUTPUT,
}

# Means "this model is unhealthy": counts toward opening its circuit.
TRIPS_BREAKER = {FailureKind.TIMEOUT, FailureKind.SERVER_ERROR, FailureKind.CONNECTION}

# Means "the whole provider is unusable": don't bother falling back to a sibling model.
PROVIDER_FATAL = {FailureKind.AUTH}


class ResilienceError(Exception):
    kind: FailureKind = FailureKind.UNKNOWN

    def __init__(self, message: str = "", *, kind: FailureKind | None = None, retry_after: float | None = None):
        super().__init__(message or self.__class__.__name__)
        if kind is not None:
            self.kind = kind
        self.retry_after = retry_after


class LLMCallError(ResilienceError):
    """A single model call failed in a classified way."""


class AllModelsFailed(ResilienceError):
    """Every model in a role's fallback chain failed."""

    def __init__(self, role: str, attempts: list[dict]):
        last = attempts[-1]["kind"] if attempts else "unknown"
        super().__init__(f"all models failed for role '{role}' (last error: {last})", kind=FailureKind(last))
        self.role = role
        self.attempts = attempts


class AgentCrash(ResilienceError):
    kind = FailureKind.AGENT_CRASH


class BudgetExceeded(ResilienceError):
    kind = FailureKind.BUDGET_EXCEEDED


class ToolError(ResilienceError):
    kind = FailureKind.TOOL_ERROR


class QuotaRegistry:
    """Process-wide record of models whose *daily* quota is exhausted.

    A per-minute 429 is worth a backoff. A per-day 429 is not: the model is unusable
    until the provider's reset time, for every run on this API key. So it is blocked
    globally until then, and every caller skips it without a network round trip."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self._until: dict[str, float] = {}

    def block(self, model: str, seconds: float) -> None:
        self._until[model] = max(self._until.get(model, 0), self.clock() + seconds)

    def blocked_for(self, model: str) -> float:
        left = self._until.get(model, 0) - self.clock()
        return left if left > 0 else 0.0

    def snapshot(self) -> dict[str, int]:
        return {m: int(self.blocked_for(m)) for m in list(self._until) if self.blocked_for(m) > 0}


QUOTAS = QuotaRegistry()


# --------------------------------------------------------------------------- breaker


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreaker:
    """Classic three-state breaker.

    CLOSED: calls flow. N consecutive unhealthy failures -> OPEN.
    OPEN: calls are rejected instantly (no network, no waiting) until cooldown.
    HALF_OPEN: exactly one probe call is let through; success closes, failure re-opens.
    """

    name: str
    threshold: int = 3
    cooldown_s: float = 20.0
    clock: callable = time.monotonic
    state: BreakerState = BreakerState.CLOSED
    failures: int = 0
    opened_at: float = 0.0
    _probe_in_flight: bool = False

    def allow(self) -> bool:
        if self.state is BreakerState.CLOSED:
            return True
        if self.state is BreakerState.OPEN:
            if self.clock() - self.opened_at >= self.cooldown_s:
                self.state = BreakerState.HALF_OPEN
                self._probe_in_flight = False
            else:
                return False
        # HALF_OPEN: single probe
        if self._probe_in_flight:
            return False
        self._probe_in_flight = True
        return True

    def record_success(self) -> BreakerState:
        self.state = BreakerState.CLOSED
        self.failures = 0
        self._probe_in_flight = False
        return self.state

    def record_failure(self, kind: FailureKind) -> BreakerState:
        if kind not in TRIPS_BREAKER:
            # e.g. malformed JSON is the model's output, not its health
            if self.state is BreakerState.HALF_OPEN:
                self._probe_in_flight = False
            return self.state
        if self.state is BreakerState.HALF_OPEN:
            self._trip()
            return self.state
        self.failures += 1
        if self.failures >= self.threshold:
            self._trip()
        return self.state

    def _trip(self) -> None:
        self.state = BreakerState.OPEN
        self.opened_at = self.clock()
        self._probe_in_flight = False

    def snapshot(self) -> dict:
        return {"name": self.name, "state": self.state.value, "failures": self.failures}


# ------------------------------------------------------------------- rate limiting


class TokenBucket:
    """Async token bucket sized to a provider's tokens-per-minute limit.

    We reserve an *estimate* before the call and settle the difference with real
    usage afterward, so the bucket matches what the provider is actually counting.
    """

    def __init__(self, tokens_per_minute: int, clock=time.monotonic):
        self.capacity = float(tokens_per_minute)
        self.rate = tokens_per_minute / 60.0
        self.tokens = self.capacity
        self.clock = clock
        self.updated = clock()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def wait_time(self, amount: float) -> float:
        self._refill()
        amount = min(amount, self.capacity)
        if self.tokens >= amount:
            return 0.0
        return (amount - self.tokens) / self.rate

    async def acquire(self, amount: float) -> float:
        """Reserve `amount` tokens; returns seconds spent waiting."""
        amount = min(amount, self.capacity)
        waited = 0.0
        async with self._lock:
            while True:
                w = self.wait_time(amount)
                if w <= 0:
                    self.tokens -= amount
                    return waited
                await asyncio.sleep(min(w, 5.0))
                waited += min(w, 5.0)

    def settle(self, reserved: float, actual: float) -> None:
        self._refill()
        self.tokens = min(self.capacity, self.tokens + (reserved - actual))

    def drain(self) -> None:
        """Provider said 429: trust it over our own accounting."""
        self._refill()
        self.tokens = min(self.tokens, 0.0)


def backoff_delay(attempt: int, base: float, cap: float, retry_after: float | None = None,
                  rng: random.Random | None = None) -> float:
    """Exponential backoff with full jitter. A server-provided Retry-After wins."""
    if retry_after is not None and retry_after > 0:
        return min(retry_after, cap * 2)
    r = rng or random
    return r.uniform(0, min(cap, base * (2 ** attempt)))


@dataclass
class Attempt:
    """One row of the audit trail for a single call."""

    role: str
    model: str
    attempt: int
    kind: str
    message: str
    task_id: str | None = None
    latency_ms: int = 0
    injected: bool = False
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "role": self.role,
            "model": self.model,
            "attempt": self.attempt,
            "kind": getattr(self.kind, "value", str(self.kind)),
            "message": self.message[:300],
            "task_id": self.task_id,
            "latency_ms": self.latency_ms,
            "injected": self.injected,
            "ts": self.ts,
        }
