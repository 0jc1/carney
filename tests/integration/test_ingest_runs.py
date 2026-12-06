from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from carney.db.models import IngestRun, ParseError
from carney.ingest import runs
from carney.ingest.bookkeeping import (
    get_state,
    get_states,
    put_state,
    record_failure,
    resolve_failure,
)

pytestmark = pytest.mark.db


def load(engine: Engine, run_id: int) -> IngestRun:
    with Session(engine) as session:
        return session.get_one(IngestRun, run_id)


def test_successful_run_saves_its_counters(clean_db: Engine) -> None:
    with runs.start_run(clean_db, source="s", kind="k", params={"a": 1}) as run:
        run.add(loaded=2)
        run.add(loaded=3, failed=1)
        run.note(day="2024-11-15")
    row = load(clean_db, run.id)
    assert (row.status, row.params, row.error) == ("succeeded", {"a": 1}, None)
    assert row.stats == {"loaded": 5, "failed": 1, "day": "2024-11-15"}
    assert row.finished_at is not None


def test_failed_run_records_the_error(clean_db: Engine) -> None:
    with pytest.raises(RuntimeError), runs.start_run(clean_db, source="s", kind="k") as run:
        raise RuntimeError("boom")
    row = load(clean_db, run.id)
    assert (row.status, row.error) == ("failed", "RuntimeError: boom")


def run_in(engine: Engine, body, ids: list[int], **kwargs) -> None:
    with runs.start_run(engine, source="s", kind="k", **kwargs) as run:
        ids.append(run.id)
        body(run)


def test_cancel_from_the_status_page(clean_db: Engine) -> None:
    def work(run: runs.Run) -> None:
        run.heartbeat(force=True)  # not cancelled yet
        assert runs.request_cancel(clean_db, run.id)
        run.heartbeat(force=True)

    ids: list[int] = []
    with pytest.raises(runs.RunCancelled):
        run_in(clean_db, work, ids)
    assert load(clean_db, ids[0]).status == "cancelled"
    assert not runs.request_cancel(clean_db, ids[0])  # no longer running


def test_cancel_from_the_job_queue(clean_db: Engine) -> None:
    stop = [False]

    def work(run: runs.Run) -> None:
        run.heartbeat(force=True)
        stop[0] = True
        run.heartbeat(force=True)

    ids: list[int] = []
    with pytest.raises(runs.RunCancelled):
        run_in(clean_db, work, ids, should_stop=lambda: stop[0])
    assert load(clean_db, ids[0]).status == "cancelled"


def test_heartbeats_are_throttled(clean_db: Engine) -> None:
    now = [0.0]
    with runs.start_run(clean_db, source="s", kind="k") as started:
        run = runs.Run(clean_db, started.id, clock=lambda: now[0])
        run.add(n=1)
        run.heartbeat()  # too soon: nothing written
        assert load(clean_db, run.id).stats == {}
        now[0] = runs.HEARTBEAT_SECONDS + 1
        run.heartbeat()
        assert load(clean_db, run.id).stats == {"n": 1}


def test_stale_runs_are_marked_failed(clean_db: Engine) -> None:
    with runs.start_run(clean_db, source="s", kind="k") as fresh:
        stale = runs.Run(clean_db, 0)
        with Session(clean_db) as session:
            dead = IngestRun(source="s", kind="k", status="running")
            session.add(dead)
            session.flush()
            session.execute(
                update(IngestRun)
                .where(IngestRun.id == dead.id)
                .values(heartbeat_at=func.now() - timedelta(hours=1))
            )
            session.commit()
            stale.id = dead.id
        assert runs.fail_stale_runs(clean_db) == 1
        assert load(clean_db, stale.id).status == "failed"
        assert load(clean_db, fresh.id).status == "running"


def test_source_state(db: Session) -> None:
    assert get_state(db, "s", "k") is None
    put_state(db, "s", "daily-index:2024-11-15", {"status": "done"})
    put_state(db, "s", "daily-index:2024-11-15", {"status": "done", "entries": 3})
    put_state(db, "s", "dataset:2024q4", {"status": "done"})
    put_state(db, "other", "daily-index:2024-11-15", {"status": "missing"})
    assert get_state(db, "s", "daily-index:2024-11-15") == {"status": "done", "entries": 3}
    assert get_states(db, "s", "daily-index:") == {
        "daily-index:2024-11-15": {"status": "done", "entries": 3}
    }
    # Prefixes are literal (no LIKE wildcards).
    assert get_states(db, "s", "daily_index") == {}


def test_failures_accumulate_until_resolved(db: Session) -> None:
    record_failure(db, source="s", document_key="acc", stage="fetch", error="not found (404)")
    try:
        raise ValueError("bad XML")
    except ValueError as exc:
        record_failure(
            db,
            source="s",
            document_key="acc",
            stage="parse",
            error=exc,
            raw_document_id=None,
            parser_version="v1",
        )
    error = db.execute(select(ParseError)).scalar_one()
    db.refresh(error)
    assert (error.stage, error.error_type, error.message, error.attempts) == (
        "parse",
        "ValueError",
        "bad XML",
        2,
    )
    assert "Traceback" in (error.detail or "")
    resolve_failure(db, source="s", document_key="acc")
    db.refresh(error)
    assert error.resolved_at is not None
    # A new failure reopens it.
    record_failure(db, source="s", document_key="acc", stage="load", error="deadlock")
    db.refresh(error)
    assert (error.resolved_at, error.attempts, error.stage) == (None, 3, "load")
