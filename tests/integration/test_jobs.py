from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from carney.config import Settings
from carney.ingest.bookkeeping import put_state
from carney.jobs import congress as congress_jobs
from carney.jobs import form13f as form13f_jobs
from carney.jobs import sec_forms
from carney.jobs.app import app, configure
from carney.jobs.sec import on_worker_start
from carney.sources.congress.house import ingest as house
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
    assert periodic["sec-schedule13-hourly"][:2] == (
        "carney.sec.schedule13_hourly",
        settings.schedules.sec_hourly,
    )
    assert periodic["sec-schedule13-nightly"][:2] == (
        "carney.sec.schedule13_nightly",
        settings.schedules.sec_nightly,
    )
    assert periodic["sec-form144-hourly"][:2] == (
        "carney.sec.form144_hourly",
        settings.schedules.sec_hourly,
    )
    assert periodic["sec-form144-nightly"][:2] == (
        "carney.sec.form144_nightly",
        settings.schedules.sec_nightly,
    )
    assert "carney.cusips.map" in app.tasks
    assert "carney.sec.form13f_rebuild" in app.tasks
    for kind in ("backfill", "bootstrap", "reparse", "retry"):
        assert f"carney.sec.insider_{kind}" in app.tasks
        assert f"carney.sec.form13f_{kind}" in app.tasks
        assert f"carney.sec.schedule13_{kind}" in app.tasks
        assert f"carney.sec.form144_{kind}" in app.tasks
    assert periodic["congress-house-daily"] == (
        "carney.congress.house_daily",
        settings.schedules.congress_daily,
        "America/New_York",
    )
    assert "carney.congress.members" in app.tasks
    assert periodic["congress-senate-daily"][:2] == (
        "carney.congress.senate_daily",
        settings.schedules.congress_daily,
    )
    for kind in ("backfill", "bootstrap", "reparse", "retry"):
        assert f"carney.congress.house_{kind}" in app.tasks
        assert f"carney.congress.senate_{kind}" in app.tasks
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
    # Congress loads on its own, from other sites.
    assert sorted(queued(clean_db)) == [
        ("carney.congress.house_bootstrap", "todo"),
        ("carney.sec.insider_bootstrap", "todo"),
    ]
    with Session(clean_db) as session:
        put_state(session, house.SOURCE, "coverage", {"from": "2026-01-01"})
        session.commit()
    with clean_db.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))
    on_worker_start(clean_db)
    assert queued(clean_db) == [("carney.sec.insider_bootstrap", "todo")]

    with clean_db.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))
    with Session(clean_db) as session:
        put_state(session, insider.SOURCE, "coverage", {"from": "2024-11-01"})
        session.commit()
    # Insider filings are in: the 13F, 13D/G and Form 144 bootstraps come next.
    on_worker_start(clean_db)
    on_worker_start(clean_db)
    assert sorted(queued(clean_db)) == [
        ("carney.sec.form13f_bootstrap", "todo"),
        ("carney.sec.form144_bootstrap", "todo"),
        ("carney.sec.schedule13_bootstrap", "todo"),
    ]

    with clean_db.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))
    with Session(clean_db) as session:
        put_state(session, form13f.SOURCE, "coverage", {"from": "2024-06-01"})
        put_state(session, "sec-13dg", "coverage", {"from": "2024-06-01"})
        put_state(session, "sec-144", "coverage", {"from": "2024-06-01"})
        session.commit()
    on_worker_start(clean_db)
    assert queued(clean_db) == []


def test_13f_13dg_and_144_bootstraps_are_not_queued_when_disabled(
    settings: Settings, clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(settings)
    disabled = settings.model_copy(
        update={
            "form13f": settings.form13f.model_copy(update={"enabled": False}),
            "schedule13": settings.schedule13.model_copy(update={"enabled": False}),
            "form144": settings.form144.model_copy(update={"enabled": False}),
        }
    )
    monkeypatch.setattr(form13f_jobs, "get_settings", lambda: disabled)
    monkeypatch.setattr(sec_forms, "get_settings", lambda: disabled)
    with Session(clean_db) as session:
        put_state(session, insider.SOURCE, "coverage", {"from": "2024-11-01"})
        put_state(session, house.SOURCE, "coverage", {"from": "2026-01-01"})
        session.commit()
    on_worker_start(clean_db)
    assert queued(clean_db) == []


def test_congress_bootstrap_is_not_queued_when_disabled(
    settings: Settings, clean_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(settings)
    off = settings.model_copy(
        update={"congress": settings.congress.model_copy(update={"house": False})}
    )
    monkeypatch.setattr(congress_jobs, "get_settings", lambda: off)
    congress_jobs.queue_bootstrap(clean_db)
    assert queued(clean_db) == []


def test_scheduled_congress_runs_skip_a_chamber_that_is_off(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = settings.model_copy(
        update={"congress": settings.congress.model_copy(update={"house": False})}
    )
    monkeypatch.setattr(congress_jobs, "get_settings", lambda: off)
    assert congress_jobs._off("schedule", "house")
    assert not congress_jobs._off("ui", "house")
    monkeypatch.setattr(congress_jobs, "get_settings", lambda: settings)
    assert not congress_jobs._off("schedule", "house")
    # The Senate is off by default: scheduled runs skip it, runs asked for by hand don't.
    assert congress_jobs._off("schedule", "senate")
    assert not congress_jobs._off("ui", "senate")
