from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from carney.config import Settings
from carney.ingest.bookkeeping import put_state
from carney.jobs import form13f as form13f_jobs
from carney.jobs.app import app, configure
from carney.jobs.sec import on_worker_start
from carney.sources.sec.form13f import ingest as form13f
from carney.sources.sec.ownership import ingest as insider

pytestmark = pytest.mark.db


def test_sec_tasks_are_scheduled_from_settings(settings: Settings) -> None:
    configure(settings)
    periodic = {
        periodic_id: (task.task.name, task.cron, str(task.tzinfo))
        for (_, periodic_id), task in app.periodic_registry.periodic_tasks.items()
    }
    assert periodic["sec-insider-hourly"] == (
        "carney.sec.insider_hourly",
        settings.schedules.sec_hourly,
        "America/New_York",
    )
    assert periodic["sec-insider-nightly"][:2] == (
        "carney.sec.insider_nightly",
        settings.schedules.sec_nightly,
    )
    assert periodic["sec-13f-hourly"][:2] == (
        "carney.sec.form13f_hourly",
        settings.schedules.sec_hourly,
    )
    assert periodic["sec-13f-nightly"][:2] == (
        "carney.sec.form13f_nightly",
        settings.schedules.sec_nightly,
    )
    assert "carney.cusips.map" in app.tasks
    assert "carney.sec.form13f_rebuild" in app.tasks
    for kind in ("backfill", "bootstrap", "reparse", "retry"):
        assert f"carney.sec.insider_{kind}" in app.tasks
        assert f"carney.sec.form13f_{kind}" in app.tasks
    assert periodic["prices-nightly"] == (
        "carney.prices.update",
        settings.schedules.prices_nightly,
        "America/New_York",
    )


def queued(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as conn:
        return [
            (row.task_name, row.status)
            for row in conn.execute(text("SELECT task_name, status FROM procrastinate_jobs"))
        ]


def test_first_start_queues_the_bootstrap_once(settings: Settings, clean_db: Engine) -> None:
    configure(settings)
    on_worker_start(clean_db)
    on_worker_start(clean_db)  # already queued
    assert queued(clean_db) == [("carney.sec.insider_bootstrap", "todo")]

    with clean_db.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))
    with Session(clean_db) as session:
        put_state(session, insider.SOURCE, "coverage", {"from": "2024-11-01"})
        session.commit()
    # Insider filings are in: the 13F bootstrap comes next.
    on_worker_start(clean_db)
    on_worker_start(clean_db)
    assert queued(clean_db) == [("carney.sec.form13f_bootstrap", "todo")]

    with clean_db.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))
    with Session(clean_db) as session:
        put_state(session, form13f.SOURCE, "coverage", {"from": "2024-06-01"})
        session.commit()
    on_worker_start(clean_db)
    assert queued(clean_db) == []


def test_13f_bootstrap_is_not_queued_when_disabled(
    settings: Settings, clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(settings)
    disabled = settings.model_copy(
        update={"form13f": settings.form13f.model_copy(update={"enabled": False})}
    )
    monkeypatch.setattr(form13f_jobs, "get_settings", lambda: disabled)
    with Session(clean_db) as session:
        put_state(session, insider.SOURCE, "coverage", {"from": "2024-11-01"})
        session.commit()
    on_worker_start(clean_db)
    assert queued(clean_db) == []
