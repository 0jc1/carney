"""Programmatic Alembic access (AD-3: migrations are versioned and applied automatically).

Two migration branches are applied together: carney's own (``carney/db/migrations/versions``)
and procrastinate's job-queue schema, which procrastinate ships as Alembic revisions.
"""

from __future__ import annotations

import os
from pathlib import Path

import procrastinate.contrib.alembic as procrastinate_alembic
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from carney.db.engine import make_engine

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
#: Tables owned by procrastinate's own migrations, ignored by autogenerate.
_FOREIGN_PREFIXES = ("procrastinate_",)
#: Serializes concurrent upgrades (e.g. app and worker starting together).
_ADVISORY_LOCK_KEY = 0x6361726E6579  # "carney"


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """Alembic autogenerate filter: skip tables managed by procrastinate."""
    return not (type_ == "table" and name and name.startswith(_FOREIGN_PREFIXES))


def alembic_config(database_url: str) -> Config:
    procrastinate_versions = Path(procrastinate_alembic.__file__).parent / "versions"
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option(
        "version_locations",
        os.pathsep.join([str(MIGRATIONS_DIR / "versions"), str(procrastinate_versions)]),
    )
    cfg.attributes["database_url"] = database_url
    return cfg


def upgrade(database_url: str, revision: str = "heads") -> None:
    """Apply all pending migrations, holding a cluster-wide advisory lock while doing so."""
    engine = make_engine(database_url, pool_size=1)
    try:
        with engine.connect() as conn:
            # A session-level lock outlives the transaction; commit so Alembic starts its own
            # (procrastinate's revisions need Alembic-managed transactions for autocommit blocks).
            conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
            conn.commit()
            try:
                cfg = alembic_config(database_url)
                cfg.attributes["connection"] = conn
                command.upgrade(cfg, revision)
                conn.commit()
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
                conn.commit()
    finally:
        engine.dispose()


def create_revision(database_url: str, message: str, *, autogenerate: bool = True) -> str:
    """Create the next carney migration (development helper). Returns the new revision id."""
    versions = MIGRATIONS_DIR / "versions"
    existing = sorted(p.name for p in versions.glob("[0-9][0-9][0-9][0-9]_*.py"))
    rev_id = f"{len(existing) + 1:04d}"
    first = not existing
    cfg = alembic_config(database_url)
    command.revision(
        cfg,
        message=message,
        autogenerate=autogenerate,
        rev_id=rev_id,
        head="base" if first else "carney@head",
        branch_label="carney" if first else None,
        version_path=str(versions),
    )
    return rev_id


def current_heads(database_url: str) -> set[str]:
    """Revisions currently applied to the database."""
    from alembic.runtime.migration import MigrationContext

    engine = make_engine(database_url, pool_size=1)
    try:
        with engine.connect() as conn:
            return set(MigrationContext.configure(conn).get_current_heads())
    finally:
        engine.dispose()


def expected_heads(database_url: str) -> set[str]:
    from alembic.script import ScriptDirectory

    return set(ScriptDirectory.from_config(alembic_config(database_url)).get_heads())


def is_up_to_date(database_url: str) -> bool:
    return current_heads(database_url) == expected_heads(database_url)
