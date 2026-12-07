"""Form 13F ingestion jobs (ING-1, ING-2, ING-11, NF-U1).

Like the Form 3/4/5 jobs (``carney.jobs.sec``): each records an ``ingest_run`` of source
``sec-13f``, stops at its next heartbeat when cancelled, and resumes when run again. Scheduled
passes do nothing while ``form13f.enabled`` is off; jobs queued by hand always run.
"""

from __future__ import annotations

import logging
from datetime import date

from procrastinate import JobContext
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import Engine

from carney.config import get_settings
from carney.db.engine import session_scope
from carney.jobs.app import QUEUE_INGEST, app, defer_in, scheduled
from carney.jobs.sec import RESUME_AFTER_SHUTDOWN, job_lock, run_sec_job
from carney.net.openfigi import OpenFigiClient
from carney.sources.identifiers import mapping
from carney.sources.sec.form13f import ingest as form13f

logger = logging.getLogger(__name__)

BOOTSTRAP_TASK = "carney.sec.form13f_bootstrap"


def _scheduled_off(triggered_by: str) -> bool:
    if triggered_by == "schedule" and not get_settings().form13f.enabled:
        logger.info("13F ingestion is disabled (form13f.enabled = false); skipping")
        return True
    return False


@scheduled(lambda s: s.schedules.sec_hourly, "sec-13f-hourly")
@app.task(
    name="carney.sec.form13f_hourly",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.form13f_hourly"),
)
def form13f_hourly(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """New 13F filings from EDGAR's latest-filings feed."""
    if _scheduled_off(triggered_by):
        return
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="hourly",
        triggered_by=triggered_by,
        params={},
        body=form13f.hourly,
    )


@scheduled(lambda s: s.schedules.sec_nightly, "sec-13f-nightly")
@app.task(
    name="carney.sec.form13f_nightly",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.form13f_nightly"),
)
def form13f_nightly(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """13F filings from the daily indexes since the last pass; retry failed fetches."""
    if _scheduled_off(triggered_by):
        return
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="nightly",
        triggered_by=triggered_by,
        params={},
        body=form13f.nightly,
    )


@app.task(
    name="carney.sec.form13f_backfill",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.sec.form13f_backfill"),
)
def form13f_backfill(
    context: JobContext,
    since: str | None = None,
    until: str | None = None,
    force: bool = False,
    triggered_by: str = "ui",
) -> None:
    """13F history: the data sets, then per filing after the latest one."""
    start = date.fromisoformat(since) if since else None
    end = date.fromisoformat(until) if until else None
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="backfill",
        triggered_by=triggered_by,
        params={"since": since, "until": until, "force": force},
        body=lambda ctx, run: form13f.backfill(ctx, run, start=start, end=end, force=force),
    )


@app.task(
    name=BOOTSTRAP_TASK,
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock(BOOTSTRAP_TASK),
)
def form13f_bootstrap(
    context: JobContext, months: int | None = None, triggered_by: str = "startup"
) -> None:
    """First run: 13F filings of the last few months (the last two quarters)."""
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="bootstrap",
        triggered_by=triggered_by,
        params={"months": months},
        body=lambda ctx, run: form13f.bootstrap(ctx, run, months=months),
    )


@app.task(
    name="carney.sec.form13f_reparse",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.form13f_reparse"),
)
def form13f_reparse(
    context: JobContext,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Parse archived 13F filings again (failed ones, outdated ones, or given accessions)."""
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="reparse",
        triggered_by=triggered_by,
        params={"accessions": accessions, "failed": failed, "outdated": outdated},
        body=lambda ctx, run: form13f.reparse(
            ctx, run, accessions=accessions, failed=failed, outdated=outdated
        ),
    )


@app.task(
    name="carney.sec.form13f_retry",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.form13f_retry"),
)
def form13f_retry(
    context: JobContext, error_ids: list[int] | None = None, triggered_by: str = "ui"
) -> None:
    """Retry failed 13F filings now: fetch them again, or parse the archived copy again."""
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="retry",
        triggered_by=triggered_by,
        params={"error_ids": error_ids},
        body=lambda ctx, run: form13f.retry_failures(ctx, run, error_ids=error_ids),
    )


@app.task(
    name="carney.cusips.map",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.cusips.map"),
)
def cusips_map(
    context: JobContext,
    cusips: list[str] | None = None,
    retry_not_found: bool = False,
    minutes: float | None = None,
    triggered_by: str = "ui",
) -> None:
    """Map 13F CUSIPs to tickers and companies (ID-1); the 13F jobs also do this after loading."""

    def body(ctx, run) -> None:
        with OpenFigiClient.from_settings(ctx.settings, ctx.engine) as figi:
            mapping.map_cusips(
                ctx, run, figi, cusips=cusips, retry_not_found=retry_not_found, minutes=minutes
            )

    run_sec_job(
        context,
        source=mapping.SOURCE,
        kind="map",
        triggered_by=triggered_by,
        params={"cusips": cusips, "retry_not_found": retry_not_found, "minutes": minutes},
        body=body,
    )


@app.task(
    name="carney.sec.form13f_rebuild",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.form13f_rebuild"),
)
def form13f_rebuild(
    context: JobContext,
    quarters: list[str] | None = None,
    everything: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Rebuild the derived 13F tables: quarters that changed, the given ones, or every one."""
    chosen = [date.fromisoformat(q) for q in quarters] if quarters else None
    run_sec_job(
        context,
        source=form13f.SOURCE,
        kind="rebuild",
        triggered_by=triggered_by,
        params={"quarters": quarters, "everything": everything},
        body=lambda ctx, run: form13f.rebuild_derived(
            ctx, run, quarters=chosen, everything=everything
        ),
    )


def queue_bootstrap(engine: Engine) -> bool:
    """Queue the 13F first-run bootstrap unless it has run, is disabled, or is queued already.
    Returns True when queued."""
    if not get_settings().form13f.enabled:
        return False
    with session_scope(engine) as session:
        if form13f.is_bootstrapped(session):
            return False
        try:
            defer_in(session, BOOTSTRAP_TASK, triggered_by="startup")
        except AlreadyEnqueued:
            return False
    logger.info("first run: queued the 13F bootstrap (the last two quarters)")
    return True
