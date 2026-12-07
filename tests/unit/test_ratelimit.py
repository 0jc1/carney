from __future__ import annotations

import pytest

from carney.net.ratelimit import LocalRateLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


def test_spaces_requests_strictly() -> None:
    clock = FakeClock()
    limiter = LocalRateLimiter(4, clock=clock, sleep=clock.sleep)
    for _ in range(5):
        limiter.acquire()
    assert clock.sleeps == [0.25, 0.25, 0.25, 0.25]


def test_idle_time_is_not_banked() -> None:
    """After a pause, requests resume at the normal pace rather than in a burst."""
    clock = FakeClock()
    limiter = LocalRateLimiter(2, clock=clock, sleep=clock.sleep)
    limiter.acquire()
    clock.now += 60
    limiter.acquire()
    limiter.acquire()
    assert clock.sleeps == [0.5]


def test_penalize_holds_everyone_back() -> None:
    clock = FakeClock()
    limiter = LocalRateLimiter(10, clock=clock, sleep=clock.sleep)
    limiter.acquire()
    limiter.penalize(30)
    limiter.acquire()
    assert clock.sleeps == [30.0]
    # A shorter penalty never shortens an existing one.
    limiter.penalize(60)
    limiter.penalize(1)
    limiter.acquire()
    assert clock.sleeps == [30.0, 60.0]


def test_rejects_non_positive_rates() -> None:
    with pytest.raises(ValueError, match="positive"):
        LocalRateLimiter(0)
