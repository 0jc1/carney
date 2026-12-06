"""Shared fixtures.

Database tests use ``CARNEY_TEST_DATABASE_URL`` (default: the dev compose database on port 5433,
database ``carney_test``). The test database is dropped and recreated once per session, then
migrated. Tests marked ``db`` are skipped when no server is reachable.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

TEST_DB_URL = os.environ.get(
    "CARNEY_TEST_DATABASE_URL",
    "postgresql+psycopg://carney:carney@localhost:5433/carney_test",
)
FIXTURES = Path(__file__).parent / "fixtures"
VALID_UA = "carney-tests tests@carney.invalid"


def pytest_configure(config: pytest.Config) -> None:
    # Keep the developer's own config and environment out of the tests.
    for key in list(os.environ):
        if key.startswith("CARNEY_") and key != "CARNEY_TEST_DATABASE_URL":
            del os.environ[key]
    empty = Path(config.rootpath) / ".pytest_cache" / "empty-carney.toml"
    empty.parent.mkdir(parents=True, exist_ok=True)
    empty.write_text("")
    os.environ["CARNEY_CONFIG"] = str(empty)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("CARNEY_TEST_NETWORK") == "1":
        return
    skip = pytest.mark.skip(reason="network test; set CARNEY_TEST_NETWORK=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def settings(tmp_path: Path):
    from carney.config import Settings

    return Settings(
        _env_file=None,
        database={"url": TEST_DB_URL},
        general={"data_dir": tmp_path / "data"},
        sec={"user_agent": VALID_UA},
    )


def _recreate_database(url: str) -> None:
    target = make_url(url)
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": target.database},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{target.database}"'))
            conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session")
def database_url() -> str:
    try:
        _recreate_database(TEST_DB_URL)
    except OperationalError as exc:
        pytest.skip(f"test database unavailable ({exc.orig}); start it with docker-compose.dev.yml")
    from carney.db import migrate

    migrate.upgrade(TEST_DB_URL)
    return TEST_DB_URL


@pytest.fixture(scope="session")
def engine(database_url: str) -> Iterator[Engine]:
    from carney.db.engine import make_engine

    eng = make_engine(database_url)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """A session whose work is rolled back after the test, even if the code under test commits."""
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def clean_db(engine: Engine) -> Iterator[Engine]:
    """For tests that need real commits across connections: truncates carney tables afterwards."""
    yield engine
    from carney.db.base import Base

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        conn.execute(text("DELETE FROM procrastinate_jobs"))
