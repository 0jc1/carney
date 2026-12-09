"""The standard set of jobs for a per-filing SEC source (Schedules 13D/G, Form 144).

``register`` defines, for one ingest module, the same tasks the Form 13F jobs have: hourly and
nightly passes (scheduled; they do nothing while the source is disabled), a backfill, a
first-run bootstrap of the last N days, reparse and retry. Each records an ``ingest_run`` of the
module's ``SOURCE``, stops at its next heartbeat when cancelled, and resumes when run again.
Tasks are named ``carney.sec.<key>_<kind>``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from types import ModuleType

from procrastinate import JobContext
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import Engine

from carney.config import Settings, get_settings
from carney.db.engine import session_scope
from carney.jobs.app import QUEUE_INGEST, app, defer_in, scheduled
from carney.jobs.sec import RESUME_AFTER_SHUTDOWN, job_lock, run_sec_job

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FormJobs:
    key: str
    module: ModuleType
    label: str
    enabled: Callable[[Settings], bool]

    def task(self, kind: str) -> str:
        return f"carney.sec.{self.key}_{kind}"

    def queue_bootstrap(self, engine: Engine) -> bool:
        """Queue the first-run bootstrap unless it has run, is disabled, or is queued already."""
        if not self.enabled(get_settings()):
            return False
        with session_scope(engine) as session:
            if self.module.is_bootstrapped(session):
                return False
            try:
                defer_in(session, self.task("bootstrap"), triggered_by="startup")
            except AlreadyEnqueued:
                return False
        logger.info("first run: queued the %s bootstrap", self.label)
        return True


def register(key: str, module: ModuleType, label: str, enabled: Callable[[Settings], bool]):
    jobs = FormJobs(key, module, label, enabled)
    source = module.SOURCE

    def scheduled_off(triggered_by: str) -> bool:
        if triggered_by == "schedule" and not enabled(get_settings()):
            logger.info("%s ingestion is disabled; skipping", label)
            return True
        return False

    def task(kind: str, **options):
        name = jobs.task(kind)
        return app.task(
            name=name, queue=QUEUE_INGEST, pass_context=True, **job_lock(name), **options
        )

    @scheduled(lambda s: s.schedules.sec_hourly, f"sec-{key}-hourly")
    @task("hourly")
    def hourly(
        context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
    ) -> None:
        if scheduled_off(triggered_by):
            return
        run_sec_job(
            context,
            source=source,
            kind="hourly",
            triggered_by=triggered_by,
            params={},
            body=module.hourly,
        )

    @scheduled(lambda s: s.schedules.sec_nightly, f"sec-{key}-nightly")
    @task("nightly")
    def nightly(
        context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
    ) -> None:
        if scheduled_off(triggered_by):
            return
        run_sec_job(
            context,
            source=source,
            kind="nightly",
            triggered_by=triggered_by,
            params={},
            body=module.nightly,
        )

    @task("backfill", retry=RESUME_AFTER_SHUTDOWN)
    def backfill(
        context: JobContext,
        since: str | None = None,
        until: str | None = None,
        force: bool = False,
        triggered_by: str = "ui",
    ) -> None:
        start = date.fromisoformat(since) if since else None
        end = date.fromisoformat(until) if until else None
        run_sec_job(
            context,
            source=source,
            kind="backfill",
            triggered_by=triggered_by,
            params={"since": since, "until": until, "force": force},
            body=lambda ctx, run: module.backfill(ctx, run, start=start, end=end, force=force),
        )

    @task("bootstrap", retry=RESUME_AFTER_SHUTDOWN)
    def bootstrap(
        context: JobContext, days: int | None = None, triggered_by: str = "startup"
    ) -> None:
        run_sec_job(
            context,
            source=source,
            kind="bootstrap",
            triggered_by=triggered_by,
            params={"days": days},
            body=lambda ctx, run: module.bootstrap(ctx, run, days=days),
        )

    @task("reparse")
    def reparse(
        context: JobContext,
        accessions: list[str] | None = None,
        failed: bool = True,
        outdated: bool = False,
        triggered_by: str = "ui",
    ) -> None:
        run_sec_job(
            context,
            source=source,
            kind="reparse",
            triggered_by=triggered_by,
            params={"accessions": accessions, "failed": failed, "outdated": outdated},
            body=lambda ctx, run: module.reparse(
                ctx, run, accessions=accessions, failed=failed, outdated=outdated
            ),
        )

    @task("retry")
    def retry(
        context: JobContext, error_ids: list[int] | None = None, triggered_by: str = "ui"
    ) -> None:
        run_sec_job(
            context,
            source=source,
            kind="retry",
            triggered_by=triggered_by,
            params={"error_ids": error_ids},
            body=lambda ctx, run: module.retry_failures(ctx, run, error_ids=error_ids),
        )

    return jobs
