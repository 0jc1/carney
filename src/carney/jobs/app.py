"""The procrastinate job app: durable, resumable, cancellable background jobs (ING-1, ING-2, BT-13).

Tasks are declared on the module-level ``app`` (see ``carney.jobs.tasks``). At process start,
``configure`` points the app at the configured database and registers the periodic schedules,
whose cron expressions come from configuration.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from procrastinate import App, PsycopgConnector
from sqlalchemy.orm import Session

from carney.config import Settings
from carney.db.engine import libpq_url

logger = logging.getLogger(__name__)

#: Queues. SEC work is serialized by the shared rate limiter anyway; analysis jobs are CPU-bound.
QUEUE_INGEST = "ingest"
QUEUE_PRICES = "prices"
QUEUE_ANALYSIS = "analysis"
QUEUE_MAINTENANCE = "maintenance"
ALL_QUEUES = (QUEUE_INGEST, QUEUE_PRICES, QUEUE_ANALYSIS, QUEUE_MAINTENANCE)

app = App(connector=PsycopgConnector(), import_paths=["carney.jobs.tasks"])

#: (task name, cron getter, periodic id), registered by ``configure``.
_schedules: list[tuple[str, Callable[[Settings], str], str]] = []
_configured = False


def scheduled(setting: Callable[[Settings], str], periodic_id: str) -> Callable[[Any], Any]:
    """Mark a task as periodic, with its cron expression read from settings at startup."""

    def decorator(task: Any) -> Any:
        _schedules.append((task.name, setting, periodic_id))
        return task

    return decorator


def configure(settings: Settings) -> App:
    """Bind the app to the configured database and register schedules. Safe to call twice."""
    global _configured
    connector = PsycopgConnector(conninfo=libpq_url(settings.database.url))
    app.connector = connector
    app.job_manager.connector = connector
    if not _configured:
        app.perform_import_paths()
        for task_name, setting, periodic_id in _schedules:
            cron = setting(settings)
            app.periodic(cron=cron, periodic_id=periodic_id, tzinfo=settings.schedules.timezone)(
                app.tasks[task_name]
            )
            logger.info(
                "scheduled %s (%s) at %r %s",
                task_name,
                periodic_id,
                cron,
                settings.schedules.timezone,
            )
        _configured = True
    return app


def defer_in(session: Session, task_name: str, **kwargs: Any) -> int:
    """Queue a job on the session's own connection, inside its transaction (the caller commits).

    Used by the API, which has no job-queue connection pool of its own. Raises
    ``procrastinate.exceptions.AlreadyEnqueued`` when the task's queueing lock is taken; the
    session stays usable, since the attempt runs in a savepoint.
    """
    with session.begin_nested():
        # Ask for the connection inside the savepoint: SQLAlchemy emits SAVEPOINT lazily.
        connection = session.connection().connection.driver_connection
        return app.configure_task(task_name, connection=connection).defer(**kwargs)
