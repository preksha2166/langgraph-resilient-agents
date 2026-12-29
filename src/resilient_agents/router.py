"""ModelRouter: the single place where an agent's LLM call becomes reliable.

For each call it walks the role's fallback chain. Per model it:
  1. checks that model's circuit breaker (if open, skip it instantly)
  2. lets chaos inject a fault (same seam a real fault comes through)
  3. limits concurrency per model (bulkhead) and reserves tokens from that model's TPM bucket
  4. calls the provider with a hard timeout
  5. classifies any failure, then retries with jittered backoff, repairs malformed
     JSON by sending the parse error back, or falls through to the next model
It also enforces the run-level token budget, and records an audit row for every attempt."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel

from .chaos import ChaosInjector
from .config import MODEL_LIMITS, PRICING, Settings
from .events import emit
from .providers import Provider
from .resilience import (
    PROVIDER_FATAL,
    QUOTAS,
    RETRYABLE_SAME_MODEL,
    AllModelsFailed,
    Attempt,
    BreakerState,
    BudgetExceeded,
    CircuitBreaker,
    FailureKind,
    LLMCallError,
    TokenBucket,
    backoff_delay,
)

# Process-wide: Groq's quota is per API key, not per run, so every run shares these.
_BUCKETS: dict[tuple[str, int], TokenBucket] = {}
_SEMAPHORES: dict[tuple[int, str], asyncio.Semaphore] = {}


def _bucket(model: str, tpm: int) -> TokenBucket:
    key = (model, tpm)
    if key not in _BUCKETS:
        _BUCKETS[key] = TokenBucket(tpm)
    return _BUCKETS[key]


class _NoLimit:
    """The simulated provider has no quota, so it must not drain the real buckets."""

    def wait_time(self, amount):
        return 0.0

    async def acquire(self, amount):
        return 0.0

    def settle(self, reserved, actual):
        pass

    def drain(self):
        pass


def _semaphore(model: str, n: int) -> asyncio.Semaphore:
    # Semaphores are bound to an event loop; key by loop so tests with fresh loops work.
    key = (id(asyncio.get_running_loop()), model)
    if key not in _SEMAPHORES:
        _SEMAPHORES[key] = asyncio.Semaphore(n)
    return _SEMAPHORES[key]


@dataclass
class CallResult:
    parsed: BaseModel
    model: str
    attempts: list[dict]
    fallbacks: list[str]
    input_tokens: int
    output_tokens: int
    latency_ms: int


@dataclass
class Usage:
    role: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    task_id: str | None = None

    @property
    def cost_usd(self) -> float:
        pin, pout = PRICING.get(self.model, (0.0, 0.0))
        return (self.input_tokens * pin + self.output_tokens * pout) / 1_000_000


@dataclass
class ModelRouter:
    provider: Provider
    settings: Settings
    chaos: ChaosInjector = field(default_factory=ChaosInjector)
    rng: random.Random = field(default_factory=lambda: random.Random(7))

    def __post_init__(self):
        # Breakers are per run here, so one demo user's chaos can't trip another's.
        # In production, put them in Redis so every replica shares health state.
        self.breakers: dict[str, CircuitBreaker] = {}
        self.usage: list[Usage] = []
        self.tokens_used = 0

    def breaker(self, model: str) -> CircuitBreaker:
        if model not in self.breakers:
            self.breakers[model] = CircuitBreaker(model, self.settings.breaker_threshold,
                                                  self.settings.breaker_cooldown_s)
        return self.breakers[model]

    def _check_budget(self, reserve: int) -> None:
        if self.tokens_used + reserve > self.settings.run_token_budget:
            raise BudgetExceeded(f"run token budget {self.settings.run_token_budget} would be exceeded "
                                 f"({self.tokens_used} used)")

    async def call(self, role: str, schema: type[BaseModel], messages: list[tuple[str, str]], *,
                   task_id: str | None = None, task_index: int | None = None,
                   max_tokens: int = 900,
                   validate: Callable[[BaseModel], str | None] | None = None) -> CallResult:
        """`validate` is a semantic check run after the schema parses (e.g. "the prose
        stops mid-sentence"). A non-None return is treated as malformed output, so it
        gets the same self-repair-then-fallback path as invalid JSON."""
        chain = self.settings.chains[role]
        attempts: list[Attempt] = []
        fallbacks: list[str] = []
        started = time.perf_counter()
        est_in = sum(len(c) for _, c in messages) // 4

        for mi, model in enumerate(chain):
            if mi > 0:
                fallbacks.append(model)
                emit("fallback", role=role, task_id=task_id, to_model=model, from_model=chain[mi - 1])
            br = self.breaker(model)
            msgs = list(messages)
            real = self.provider.name != "simulated"
            if real and (left := QUOTAS.blocked_for(model)) > 0:
                attempts.append(Attempt(role, model, 0, FailureKind.QUOTA_EXHAUSTED,
                                        f"daily quota exhausted for {model}; resets in {int(left)}s", task_id))
                emit("circuit_skip", role=role, task_id=task_id, model=model, reason="quota",
                     resets_in_s=int(left))
                continue

            for n in range(self.settings.attempts_per_model):
                if not br.allow():
                    a = Attempt(role, model, n + 1, FailureKind.CIRCUIT_OPEN,
                                f"circuit open for {model}, skipped without calling", task_id)
                    attempts.append(a)
                    emit("circuit_skip", role=role, task_id=task_id, model=model)
                    break  # next model

                self._check_budget(est_in + max_tokens)
                t0 = time.perf_counter()
                injected = False
                try:
                    mode = await self.chaos.before_llm(role, task_index, model)
                    injected = mode is not None
                    if mode == "malformed":
                        raise LLMCallError("[chaos] model returned invalid JSON: Expecting ',' delimiter: "
                                           "line 4 column 3 (char 211)", kind=FailureKind.MALFORMED_OUTPUT)

                    limits = MODEL_LIMITS.get(model, {})
                    out_cap = min(max_tokens, limits.get("max_out") or max_tokens)
                    sim = self.provider.name == "simulated"
                    bucket = _NoLimit() if sim else _bucket(model, self.settings.tokens_per_minute)
                    # Some models also have a small output-tokens/minute budget (qwen: 1000).
                    obucket = (_bucket(f"{model}#out", limits["otpm"]) if limits.get("otpm") and not sim
                               else _NoLimit())
                    reserve = est_in + out_cap // 2
                    if (ow := obucket.wait_time(out_cap)) > 0.5:
                        emit("throttle", role=role, task_id=task_id, model=model, wait_s=round(ow, 1))
                    if (w := bucket.wait_time(reserve)) > 0.5:
                        emit("throttle", role=role, task_id=task_id, model=model, wait_s=round(w, 1))
                    async with _semaphore(model, self.settings.per_model_concurrency):
                        await obucket.acquire(out_cap)
                        await bucket.acquire(reserve)
                        try:
                            comp = await self.provider.complete(model, msgs, schema, out_cap,
                                                                self.settings.llm_timeout_s)
                        except LLMCallError as e:
                            bucket.settle(reserve, reserve)
                            obucket.settle(out_cap, out_cap)
                            if e.kind is FailureKind.RATE_LIMIT:
                                bucket.drain()
                                obucket.drain()
                            raise
                        bucket.settle(reserve, comp.input_tokens + comp.output_tokens)
                        obucket.settle(out_cap, comp.output_tokens)

                    if comp.parsed is None:
                        raise LLMCallError(f"output failed schema validation: {comp.parse_error or 'empty'}",
                                           kind=FailureKind.MALFORMED_OUTPUT)
                    if validate is not None and (problem := validate(comp.parsed)):
                        raise LLMCallError(f"output failed semantic validation: {problem}",
                                           kind=FailureKind.MALFORMED_OUTPUT)
                except LLMCallError as e:
                    latency = int((time.perf_counter() - t0) * 1000)
                    injected = injected or str(e).startswith("[chaos]")
                    a = Attempt(role, model, n + 1, e.kind, str(e), task_id, latency, injected)
                    attempts.append(a)
                    was = br.state
                    state = br.record_failure(e.kind)
                    emit("llm_error", role=role, task_id=task_id, model=model, attempt=n + 1,
                         kind=e.kind.value, message=str(e)[:200], injected=injected)
                    if state is BreakerState.OPEN and was is not BreakerState.OPEN:
                        emit("circuit_open", model=model, cooldown_s=self.settings.breaker_cooldown_s)

                    if e.kind in PROVIDER_FATAL:
                        raise AllModelsFailed(role, [x.as_dict() for x in attempts]) from e
                    if e.kind is FailureKind.QUOTA_EXHAUSTED:
                        wait = e.retry_after or 3600.0
                        if not injected:
                            QUOTAS.block(model, wait)
                        emit("circuit_open", model=model, cooldown_s=int(wait), reason="quota")
                        break  # retrying a daily quota is pointless; next model
                    if e.kind not in RETRYABLE_SAME_MODEL or n + 1 >= self.settings.attempts_per_model:
                        break  # give up on this model
                    if e.kind is FailureKind.MALFORMED_OUTPUT:
                        # Self-repair: show the model its own mistake.
                        msgs = list(messages) + [("human", f"Your previous reply was rejected: {str(e)[:300]}. "
                                                             "Reply again with ONLY valid JSON matching the schema.")]
                        emit("repair", role=role, task_id=task_id, model=model)
                    delay = backoff_delay(n, self.settings.backoff_base_s, self.settings.backoff_max_s,
                                          e.retry_after, self.rng)
                    emit("retry", role=role, task_id=task_id, model=model, attempt=n + 2,
                         delay_s=round(delay, 2), reason=e.kind.value)
                    await asyncio.sleep(delay)
                    continue

                # success
                latency = int((time.perf_counter() - t0) * 1000)
                br.record_success()
                used = comp.input_tokens + comp.output_tokens
                self.tokens_used += used
                u = Usage(role, model, comp.input_tokens, comp.output_tokens, latency, task_id)
                self.usage.append(u)
                emit("llm_ok", role=role, task_id=task_id, model=model, latency_ms=latency,
                     tokens=used, attempt=n + 1)
                return CallResult(comp.parsed, model, [x.as_dict() for x in attempts], fallbacks,
                                  comp.input_tokens, comp.output_tokens,
                                  int((time.perf_counter() - started) * 1000))

        raise AllModelsFailed(role, [x.as_dict() for x in attempts])
