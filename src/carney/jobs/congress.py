"""Congress jobs (CG-1, CG-7, ING-1): members, and each chamber's reports daily.

Like the SEC jobs, each opens an ``ingest_run`` for the status page, stops at its next heartbeat
when cancelled, and resumes where it left off when run again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any

from procrastinate import JobContext
from procrastinate.exceptions import AlreadyEnqueued, JobAborted
from sqlalchemy import Engine

from carney.config import get_settings
from carney.db.engine import get_engine, session_scope
from carney.ingest.runs import Run, RunCancelled, start_run
from carney.jobs.app import QUEUE_INGEST, app, scheduled
from carney.jobs.sec import RESUME_AFTER_SHUTDOWN, job_lock
from carney.sources.congress import members
from carney.sources.congress.context import CongressContext, open_congress
from carney.sources.congress.house import ingest as house
from carney.sources.congress.senate import ingest as senate

logger = logging.getLogger(__name__)


def run_congress_job(
    context: JobContext,
    *,
    source: str,
    kind: str,
    triggered_by: str,
    params: dict[str, Any],
    body: Callable[[CongressContext, Run], None],
) -> None:
    """Run ``body`` with a Congress context, recorded as an ingest run of ``source``."""
    settings = get_settings()
    engine = get_engine()
    try:
        with (
            open_congress(settings, engine) as ctx,
            start_run(
                engine,
                source=source,
                kind=kind,
                triggered_by=triggered_by,
                params=params,
                job_id=context.job.id,
                should_stop=context.should_abort,
            ) as run,
        ):
            body(ctx, run)
    except RunCancelled as exc:
        raise JobAborted(str(exc)) from exc


@app.task(
    name="carney.congress.members",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.members"),
)
def members_refresh(context: JobContext, triggered_by: str = "ui") -> None:
    """Members of Congress, their terms and committees (the daily jobs also do this weekly)."""
    run_congress_job(
        context,
        source=members.SOURCE,
        kind="refresh",
        triggered_by=triggered_by,
        params={},
        body=lambda ctx, run: members.refresh(ctx, run),
    )


def _off(triggered_by: str, chamber: str) -> bool:
    """Scheduled runs skip a chamber that is turned off; jobs queued by hand always run."""
    settings = get_settings().congress
    enabled = settings.enabled and getattr(settings, chamber)
    if triggered_by == "schedule" and not enabled:
        logger.info("congress.%s is off; skipping the scheduled run", chamber)
        return True
    return False


def _house(
    context: JobContext,
    *,
    kind: str,
    triggered_by: str,
    params: dict[str, Any],
    body: Callable[[CongressContext, Run], None],
) -> None:
    run_congress_job(
        context,
        source=house.SOURCE,
        kind=kind,
        triggered_by=triggered_by,
        params=params,
        body=body,
    )


@scheduled(lambda s: s.schedules.congress_daily, "congress-house-daily")
@app.task(
    name="carney.congress.house_daily",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.house_daily"),
)
def house_daily(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """New House PTRs: this year's index, then every report not loaded yet."""
    if _off(triggered_by, "house"):
        return
    _house(context, kind="daily", triggered_by=triggered_by, params={}, body=house.daily)


@app.task(
    name="carney.congress.house_backfill",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.congress.house_backfill"),
)
def house_backfill(
    context: JobContext,
    since: str | None = None,
    until: str | None = None,
    force: bool = False,
    triggered_by: str = "ui",
) -> None:
    """House PTR history: every year's index from the start date, then each report."""
    start = date.fromisoformat(since) if since else None
    end = date.fromisoformat(until) if until else None
    _house(
        context,
        kind="backfill",
        triggered_by=triggered_by,
        params={"since": since, "until": until, "force": force},
        body=lambda ctx, run: house.backfill(ctx, run, start=start, end=end, force=force),
    )


@app.task(
    name="carney.congress.house_bootstrap",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.congress.house_bootstrap"),
)
def house_bootstrap(context: JobContext, triggered_by: str = "startup") -> None:
    """First run: members, then this year's House PTRs."""
    _house(context, kind="bootstrap", triggered_by=triggered_by, params={}, body=house.bootstrap)


@app.task(
    name="carney.congress.house_reparse",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.house_reparse"),
)
def house_reparse(
    context: JobContext,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Read archived House PTRs again (failed ones, outdated ones, or given document IDs)."""
    _house(
        context,
        kind="reparse",
        triggered_by=triggered_by,
        params={"accessions": accessions, "failed": failed, "outdated": outdated},
        body=lambda ctx, run: house.reparse(
            ctx, run, accessions=accessions, failed=failed, outdated=outdated
        ),
    )


@app.task(
    name="carney.congress.house_retry",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.house_retry"),
)
def house_retry(
    context: JobContext, error_ids: list[int] | None = None, triggered_by: str = "ui"
) -> None:
    """Retry failed House PTRs now: fetch them again, or read the archived copy again."""
    _house(
        context,
        kind="retry",
        triggered_by=triggered_by,
        params={"error_ids": error_ids},
        body=lambda ctx, run: house.retry_failures(ctx, run, error_ids=error_ids),
    )


def queue_bootstrap(engine: Engine) -> None:
    """Queue the first-run Congress load until it has completed once (NF-U1)."""
    settings = get_settings().congress
    if not (settings.enabled and settings.house):
        return
    with session_scope(engine) as session:
        if house.is_bootstrapped(session):
            return
    try:
        with app.open():
            house_bootstrap.defer()
        logger.info("first run: queued members and this year's House PTRs")
    except AlreadyEnqueued:
        pass


# --- Senate -------------------------------------------------------------------------------------


def _senate(
    context: JobContext,
    *,
    kind: str,
    triggered_by: str,
    params: dict[str, Any],
    body: Callable[[CongressContext, Run], None],
) -> None:
    run_congress_job(
        context,
        source=senate.SOURCE,
        kind=kind,
        triggered_by=triggered_by,
        params=params,
        body=body,
    )


def _senate_daily(ctx: CongressContext, run: Run) -> None:
    with ctx.sessions() as session:
        loaded = senate.is_bootstrapped(session)
    (senate.daily if loaded else senate.bootstrap)(ctx, run)


@scheduled(lambda s: s.schedules.congress_daily, "congress-senate-daily")
@app.task(
    name="carney.congress.senate_daily",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.senate_daily"),
)
def senate_daily(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """New Senate PTRs: the eFD search since the last one (this year's, until it has loaded
    once), then every report not loaded yet. Stops, and says why, when the eFD refuses."""
    if _off(triggered_by, "senate"):
        return
    _senate(context, kind="daily", triggered_by=triggered_by, params={}, body=_senate_daily)


@app.task(
    name="carney.congress.senate_backfill",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.congress.senate_backfill"),
)
def senate_backfill(
    context: JobContext,
    since: str | None = None,
    until: str | None = None,
    force: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Senate PTR history: the eFD search year by year from the start date, then each report."""
    start = date.fromisoformat(since) if since else None
    end = date.fromisoformat(until) if until else None
    _senate(
        context,
        kind="backfill",
        triggered_by=triggered_by,
        params={"since": since, "until": until, "force": force},
        body=lambda ctx, run: senate.backfill(ctx, run, start=start, end=end, force=force),
    )


@app.task(
    name="carney.congress.senate_bootstrap",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.congress.senate_bootstrap"),
)
def senate_bootstrap(context: JobContext, triggered_by: str = "ui") -> None:
    """This year's Senate PTRs."""
    _senate(context, kind="bootstrap", triggered_by=triggered_by, params={}, body=senate.bootstrap)


@app.task(
    name="carney.congress.senate_reparse",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.senate_reparse"),
)
def senate_reparse(
    context: JobContext,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Read archived Senate report pages again (no requests to the eFD)."""
    _senate(
        context,
        kind="reparse",
        triggered_by=triggered_by,
        params={"accessions": accessions, "failed": failed, "outdated": outdated},
        body=lambda ctx, run: senate.reparse(
            ctx, run, accessions=accessions, failed=failed, outdated=outdated
        ),
    )


@app.task(
    name="carney.congress.senate_retry",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.congress.senate_retry"),
)
def senate_retry(
    context: JobContext, error_ids: list[int] | None = None, triggered_by: str = "ui"
) -> None:
    """Retry failed Senate PTRs now: fetch them again, or read the archived copy again."""
    _senate(
        context,
        kind="retry",
        triggered_by=triggered_by,
        params={"error_ids": error_ids},
        body=lambda ctx, run: senate.retry_failures(ctx, run, error_ids=error_ids),
    )
