from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import Engine, text

from carney.net.ratelimit import PostgresRateLimiter

pytestmark = pytest.mark.db


def test_reserves_strictly_spaced_slots(clean_db: Engine) -> None:
    sleeps: list[float] = []
    limiter = PostgresRateLimiter(clean_db, "test-spacing", 2, sleep=sleeps.append)
    for _ in range(3):
        limiter.acquire()
    # The first request goes at once; later ones wait for their reserved slot.
    assert len(sleeps) == 2
    assert 0.3 < sleeps[0] <= 0.5
    assert 0.8 < sleeps[1] <= 1.0


def test_penalty_is_shared_by_every_limiter_on_the_key(clean_db: Engine) -> None:
    first = PostgresRateLimiter(clean_db, "test-penalty", 5, sleep=lambda s: None)
    sleeps: list[float] = []
    second = PostgresRateLimiter(clean_db, "test-penalty", 5, sleep=sleeps.append)
    first.penalize(30)
    second.acquire()
    assert sleeps
    assert 29 < sleeps[0] <= 30
    with clean_db.connect() as conn:
        keys = conn.execute(text("SELECT key FROM rate_limiter ORDER BY key")).scalars().all()
    assert keys == ["test-penalty"]


def test_concurrent_callers_share_one_budget(clean_db: Engine) -> None:
    limiter = PostgresRateLimiter(clean_db, "test-threads", 40)
    start = time.monotonic()
    threads = [
        threading.Thread(target=lambda: [limiter.acquire() for _ in range(3)]) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 12 requests at 40/s need at least 11 intervals of 25 ms.
    assert time.monotonic() - start >= 11 * 0.025 - 0.01
