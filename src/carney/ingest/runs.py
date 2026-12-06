"""Ingestion runs: one ``ingest_run`` row per execution, with live counters (ING-10).

A run is opened with ``start_run`` around the work. The work reports progress with ``Run.add``
and calls ``Run.heartbeat`` between units of work: that saves the counters (at most every few
seconds) and raises ``RunCancelled`` when cancellation was requested, either from the status page
(the row's status set to ``cancelling``) or by the job queue (procrastinate abort).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from sqlalchemy import Engine, func, insert, update

from carney.db.models import IngestRun

logger = logging.getLogger(__name__)

#: Counters are written at most this often (seconds) unless forced.
HEARTBEAT_SECONDS = 10.0
#: A running run without a heartbeat for this long is presumed dead (crash, kill).
STALE_AFTER = timedelta(minutes=15)

RUNNING = "running"
CANCELLING = "cancelling"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"


class RunCancelled(Exception):  # noqa: N818 (a control-flow signal, not an error)
    """Raised inside a run when it was asked to stop."""


class Run:
    def __init__(
        self,
        engine: Engine,
        run_id: int,
        *,
        should_stop: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.engine = engine
        self.id = run_id
        self.stats: dict[str, Any] = {}
        self._should_stop = should_stop
        self._clock = clock
        self._last_beat = clock()

    def add(self, **counts: int) -> None:
        """Increment counters."""
        for key, value in counts.items():
            self.stats[key] = self.stats.get(key, 0) + value

    def note(self, **values: str | int | float | None) -> None:
        """Set informational values (e.g. the period being worked on)."""
        self.stats.update(values)

    def heartbeat(self, *, force: bool = False) -> None:
        """Save counters and check for cancellation; cheap to call often."""
        now = self._clock()
        if not force and now - self._last_beat < HEARTBEAT_SECONDS:
            return
        self._last_beat = now
        with self.engine.begin() as conn:
            status = conn.execute(
                update(IngestRun)
                .where(IngestRun.id == self.id)
                .values(stats=dict(self.stats), heartbeat_at=func.now())
                .returning(IngestRun.status)
            ).scalar_one()
        logger.info("run %d: %s", self.id, self.stats)
        if status == CANCELLING or (self._should_stop is not None and self._should_stop()):
            raise RunCancelled(f"run {self.id} was cancelled")


def _finish(engine: Engine, run: Run, status: str, error: str | None) -> None:
    if status == SUCCEEDED:
        run.stats.pop("stage", None)  # where it was; only useful while running or after a failure
    try:
        with engine.begin() as conn:
            conn.execute(
                update(IngestRun)
                .where(IngestRun.id == run.id)
                .values(
                    status=status,
                    error=error,
                    stats=dict(run.stats),
                    heartbeat_at=func.now(),
                    finished_at=func.now(),
                )
            )
    except Exception:
        logger.exception("could not record the end of run %d", run.id)


@contextmanager
def start_run(
    engine: Engine,
    *,
    source: str,
    kind: str,
    triggered_by: str = "schedule",
    params: dict[str, Any] | None = None,
    job_id: int | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Iterator[Run]:
    """Record a run around the enclosed work; its outcome is saved however the block exits."""
    with engine.begin() as conn:
        run_id = conn.execute(
            insert(IngestRun)
            .values(
                source=source,
                kind=kind,
                status=RUNNING,
                triggered_by=triggered_by,
                params=params or {},
                job_id=job_id,
                heartbeat_at=func.now(),
            )
            .returning(IngestRun.id)
        ).scalar_one()
    run = Run(engine, run_id, should_stop=should_stop)
    logger.info("run %d started: %s %s %s", run_id, source, kind, params or "")
    try:
        yield run
    except RunCancelled:
        _finish(engine, run, CANCELLED, None)
        logger.info("run %d cancelled", run_id)
        raise
    except KeyboardInterrupt:
        _finish(engine, run, CANCELLED, "interrupted")
        raise
    except BaseException as exc:
        _finish(engine, run, FAILED, f"{type(exc).__name__}: {exc}"[:4000])
        logger.exception("run %d failed", run_id)
        raise
    else:
        _finish(engine, run, SUCCEEDED, None)
        logger.info("run %d succeeded: %s", run_id, run.stats)


def request_cancel(engine: Engine, run_id: int) -> bool:
    """Ask a running run to stop at its next heartbeat. False if it isn't running."""
    with engine.begin() as conn:
        changed = conn.execute(
            update(IngestRun)
            .where(IngestRun.id == run_id, IngestRun.status == RUNNING)
            .values(status=CANCELLING)
        ).rowcount
    return bool(changed)


def fail_stale_runs(engine: Engine, stale_after: timedelta = STALE_AFTER) -> int:
    """Mark runs whose process died (no heartbeat for ``stale_after``) as failed."""
    last_sign = func.coalesce(IngestRun.heartbeat_at, IngestRun.started_at)
    with engine.begin() as conn:
        count = conn.execute(
            update(IngestRun)
            .where(
                IngestRun.status.in_([RUNNING, CANCELLING]),
                last_sign < func.now() - stale_after,
            )
            .values(status=FAILED, error="interrupted: the process stopped", finished_at=func.now())
        ).rowcount
    if count:
        logger.warning("marked %d interrupted run(s) as failed", count)
    return count
