"""SEC ingestion jobs: Forms 3, 4 and 5 (ING-1, ING-2, ING-11, NF-U1), and what all SEC jobs
share (13F jobs are in ``carney.jobs.form13f``).

Each job opens an ``ingest_run`` for the status page. A job aborted from the queue, or a run
cancelled from the status page, stops at its next heartbeat. Work done so far is committed, and
running the job again resumes it. Jobs interrupted by a worker shutdown are retried.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any

from procrastinate import JobContext, RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued, JobAborted
from sqlalchemy import Engine

from carney.config import get_settings
from carney.db.engine import get_engine, session_scope
from carney.ingest.runs import Run, RunCancelled, start_run
from carney.jobs.app import QUEUE_INGEST, app, scheduled
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.ownership import ingest as insider

logger = logging.getLogger(__name__)

#: Retry only jobs aborted by a worker shutdown (procrastinate retries no other aborts).
RESUME_AFTER_SHUTDOWN = RetryStrategy(max_attempts=20, wait=30, retry_exceptions={JobAborted})


def run_sec_job(
    context: JobContext,
    *,
    source: str,
    kind: str,
    triggered_by: str,
    params: dict[str, Any],
    body: Callable[[SecContext, Run], None],
) -> None:
    """Run ``body`` with an SEC context, recorded as an ingest run of ``source``."""
    settings = get_settings()
    engine = get_engine()
    try:
        with (
            open_sec(settings, engine) as ctx,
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


def _run(
    context: JobContext,
    *,
    kind: str,
    triggered_by: str,
    params: dict[str, Any],
    body: Callable[[SecContext, Run], None],
) -> None:
    run_sec_job(
        context,
        source=insider.SOURCE,
        kind=kind,
        triggered_by=triggered_by,
        params=params,
        body=body,
    )


def job_lock(name: str) -> dict[str, str]:
    """One running and one queued job per task at most."""
    return {"lock": name, "queueing_lock": name}


@scheduled(lambda s: s.schedules.sec_hourly, "sec-insider-hourly")
@app.task(
    name="carney.sec.insider_hourly",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.insider_hourly"),
)
def insider_hourly(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """New Forms 3/4/5 from EDGAR's latest-filings feed."""
    _run(context, kind="hourly", triggered_by=triggered_by, params={}, body=insider.hourly)


@scheduled(lambda s: s.schedules.sec_nightly, "sec-insider-nightly")
@app.task(
    name="carney.sec.insider_nightly",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.insider_nightly"),
)
def insider_nightly(
    context: JobContext, timestamp: int | None = None, triggered_by: str = "schedule"
) -> None:
    """Forms 3/4/5 from the daily indexes since the last pass; retry failed fetches."""
    _run(context, kind="nightly", triggered_by=triggered_by, params={}, body=insider.nightly)


@app.task(
    name="carney.sec.insider_backfill",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.sec.insider_backfill"),
)
def insider_backfill(
    context: JobContext,
    since: str | None = None,
    until: str | None = None,
    force: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Forms 3/4/5 history: quarterly data sets, then per filing after the latest one."""
    start = date.fromisoformat(since) if since else None
    end = date.fromisoformat(until) if until else None
    _run(
        context,
        kind="backfill",
        triggered_by=triggered_by,
        params={"since": since, "until": until, "force": force},
        body=lambda ctx, run: insider.backfill(ctx, run, start=start, end=end, force=force),
    )


@app.task(
    name="carney.sec.insider_bootstrap",
    queue=QUEUE_INGEST,
    pass_context=True,
    retry=RESUME_AFTER_SHUTDOWN,
    **job_lock("carney.sec.insider_bootstrap"),
)
def insider_bootstrap(context: JobContext, triggered_by: str = "startup") -> None:
    """First run: the last 30 days of Forms 3/4/5, then the 13F, 13D/G and Form 144
    bootstraps are queued."""
    _run(context, kind="bootstrap", triggered_by=triggered_by, params={}, body=insider.bootstrap)
    from carney.jobs import form13f, form144, schedule13  # here: they import this module

    form13f.queue_bootstrap(get_engine())
    schedule13.JOBS.queue_bootstrap(get_engine())
    form144.JOBS.queue_bootstrap(get_engine())


@app.task(
    name="carney.sec.insider_reparse",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.insider_reparse"),
)
def insider_reparse(
    context: JobContext,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
    triggered_by: str = "ui",
) -> None:
    """Parse archived Forms 3/4/5 again (failed ones, outdated ones, or given accessions)."""
    _run(
        context,
        kind="reparse",
        triggered_by=triggered_by,
        params={"accessions": accessions, "failed": failed, "outdated": outdated},
        body=lambda ctx, run: insider.reparse(
            ctx, run, accessions=accessions, failed=failed, outdated=outdated
        ),
    )


@app.task(
    name="carney.sec.insider_retry",
    queue=QUEUE_INGEST,
    pass_context=True,
    **job_lock("carney.sec.insider_retry"),
)
def insider_retry(
    context: JobContext, error_ids: list[int] | None = None, triggered_by: str = "ui"
) -> None:
    """Retry failed Forms 3/4/5 now: fetch them again, or parse the archived copy again."""
    _run(
        context,
        kind="retry",
        triggered_by=triggered_by,
        params={"error_ids": error_ids},
        body=lambda ctx, run: insider.retry_failures(ctx, run, error_ids=error_ids),
    )


def on_worker_start(engine: Engine) -> None:
    """Queue the first-run bootstraps until they have completed once (NF-U1): Forms 3/4/5
    first, then (queued when that finishes) 13F, 13D/G and Form 144. Congress loads on its own
    (other sites)."""
    from carney.jobs import congress, form13f, form144, schedule13

    congress.queue_bootstrap(engine)
    with session_scope(engine) as session:
        bootstrapped = insider.is_bootstrapped(session)
    if bootstrapped:
        form13f.queue_bootstrap(engine)
        schedule13.JOBS.queue_bootstrap(engine)
        form144.JOBS.queue_bootstrap(engine)
        return
    try:
        with app.open():
            insider_bootstrap.defer()
        logger.info("first run: queued the 30-day Form 3/4/5 bootstrap")
    except AlreadyEnqueued:
        pass
