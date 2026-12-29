import random

import pytest

from resilient_agents.resilience import (
    BreakerState,
    CircuitBreaker,
    FailureKind,
    TokenBucket,
    backoff_delay,
)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_breaker_opens_after_threshold_and_rejects_instantly():
    clk = Clock()
    br = CircuitBreaker("m", threshold=3, cooldown_s=10, clock=clk)
    for _ in range(2):
        assert br.allow()
        br.record_failure(FailureKind.SERVER_ERROR)
    assert br.state is BreakerState.CLOSED
    br.record_failure(FailureKind.TIMEOUT)
    assert br.state is BreakerState.OPEN
    assert not br.allow()


def test_breaker_half_open_single_probe_then_close():
    clk = Clock()
    br = CircuitBreaker("m", threshold=1, cooldown_s=10, clock=clk)
    br.record_failure(FailureKind.SERVER_ERROR)
    clk.t = 10.5
    assert br.allow()  # the one probe
    assert br.state is BreakerState.HALF_OPEN
    assert not br.allow()  # no second concurrent probe
    br.record_success()
    assert br.state is BreakerState.CLOSED and br.allow()


def test_breaker_half_open_failure_reopens():
    clk = Clock()
    br = CircuitBreaker("m", threshold=1, cooldown_s=10, clock=clk)
    br.record_failure(FailureKind.SERVER_ERROR)
    clk.t = 11
    assert br.allow()
    br.record_failure(FailureKind.CONNECTION)
    assert br.state is BreakerState.OPEN
    assert not br.allow()


def test_malformed_output_does_not_trip_breaker():
    br = CircuitBreaker("m", threshold=1)
    br.record_failure(FailureKind.MALFORMED_OUTPUT)
    br.record_failure(FailureKind.RATE_LIMIT)
    assert br.state is BreakerState.CLOSED


def test_token_bucket_wait_time_and_settle():
    clk = Clock()
    b = TokenBucket(6000, clock=clk)  # 100 tokens / s
    assert b.wait_time(6000) == 0
    b.tokens = 0
    assert b.wait_time(500) == pytest.approx(5.0)
    clk.t = 5
    assert b.wait_time(500) == pytest.approx(0.0)
    b.settle(reserved=500, actual=200)  # refund unused reservation
    assert b.tokens == pytest.approx(800)


def test_token_bucket_drain_on_429():
    b = TokenBucket(6000)
    b.drain()
    assert b.tokens <= 0


def test_backoff_respects_retry_after_and_cap():
    rng = random.Random(0)
    assert backoff_delay(0, 0.5, 8, retry_after=3) == 3
    for n in range(10):
        assert 0 <= backoff_delay(n, 0.5, 8, rng=rng) <= 8
