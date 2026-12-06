from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect

from carney.api.app import create_app
from carney.db import migrate
from carney.db.base import Base

pytestmark = pytest.mark.db


def test_migrations_create_every_model_table(engine: Engine, database_url: str) -> None:
    tables = set(inspect(engine).get_table_names())
    assert {t.name for t in Base.metadata.sorted_tables} <= tables
    assert "procrastinate_jobs" in tables  # job queue schema comes from procrastinate's branch
    assert migrate.is_up_to_date(database_url)


def test_upgrade_is_idempotent(database_url: str) -> None:
    migrate.upgrade(database_url)
    assert migrate.is_up_to_date(database_url)


def test_models_match_migrations(engine: Engine, database_url: str) -> None:
    """Autogenerate finds nothing to do: every model change has a migration."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    with engine.connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"include_object": migrate.include_object, "compare_type": True}
        )
        assert compare_metadata(context, Base.metadata) == []


def test_health_reports_database(settings, engine: Engine) -> None:
    client = TestClient(create_app(settings, engine=engine))
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["database"] is True
