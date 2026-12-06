"""Request pacing (ING-4, NF-C1).

Both limiters space requests strictly: each caller reserves the next free slot
(``slot = max(next_slot, now)``, then ``next_slot = slot + 1/rate``) and sleeps until it.
``PostgresRateLimiter`` keeps ``next_slot`` in the database, so every carney process (API, worker,
CLI) shares one budget per remote host. ``penalize`` pushes the next slot out for everyone, which is
how one process's 403/429 makes all of them back off.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol

from sqlalchemy import Engine, text


class RateLimiter(Protocol):
    def acquire(self) -> None:
        """Block until the caller may send one request."""

    def penalize(self, seconds: float) -> None:
        """Hold back every caller for at least ``seconds``."""


class LocalRateLimiter:
    """Strict spacing within one process; thread-safe."""

    def __init__(
        self,
        rate: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.interval = 1.0 / rate
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            slot = max(self._next, now)
            self._next = slot + self.interval
        if slot > now:
            self._sleep(slot - now)

    def penalize(self, seconds: float) -> None:
        with self._lock:
            self._next = max(self._next, self._clock() + seconds)


_RESERVE = text(
    """
    INSERT INTO rate_limiter (key, next_slot)
    VALUES (:key, clock_timestamp() + make_interval(secs => :interval))
    ON CONFLICT (key) DO UPDATE
        SET next_slot = GREATEST(rate_limiter.next_slot, clock_timestamp())
                        + make_interval(secs => :interval)
    RETURNING EXTRACT(EPOCH FROM (next_slot - clock_timestamp()))::float8 - :interval
    """
)

_PENALIZE = text(
    """
    INSERT INTO rate_limiter (key, next_slot)
    VALUES (:key, clock_timestamp() + make_interval(secs => :seconds))
    ON CONFLICT (key) DO UPDATE
        SET next_slot = GREATEST(rate_limiter.next_slot,
                                 clock_timestamp() + make_interval(secs => :seconds))
    """
)


class PostgresRateLimiter:
    """Strict spacing shared by every process connected to the same database."""

    def __init__(
        self,
        engine: Engine,
        key: str,
        rate: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.engine = engine
        self.key = key
        self.interval = 1.0 / rate
        self._sleep = sleep

    def acquire(self) -> None:
        with self.engine.begin() as conn:
            delay = conn.execute(
                _RESERVE, {"key": self.key, "interval": self.interval}
            ).scalar_one()
        if delay > 0:
            self._sleep(delay)

    def penalize(self, seconds: float) -> None:
        with self.engine.begin() as conn:
            conn.execute(_PENALIZE, {"key": self.key, "seconds": float(seconds)})
