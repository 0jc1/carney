"""Background tasks. Every task module must be imported here so workers can find it."""

from __future__ import annotations

from procrastinate import JobContext

from carney.jobs import (  # noqa: F401 (registers their tasks)
    backtest,
    congress,
    form13f,
    form144,
    prices,
    schedule13,
    sec,
)
from carney.jobs.app import QUEUE_MAINTENANCE, app, scheduled

#: Finished job records are pruned after this long; ``ingest_run`` keeps the durable history.
JOB_RETENTION_HOURS = 24 * 30


@scheduled(lambda settings: "*/10 * * * *", "retry-stalled-jobs")
@app.task(
    name="carney.retry_stalled_jobs",
    queue=QUEUE_MAINTENANCE,
    pass_context=True,
    queueing_lock="carney.retry_stalled_jobs",
)
async def retry_stalled_jobs(context: JobContext, timestamp: int) -> None:
    """Requeue jobs left running by a worker that died (no heartbeat); they resume from their
    last committed point."""
    manager = context.app.job_manager
    for job in await manager.get_stalled_jobs():
        await manager.retry_job(job)


@scheduled(lambda settings: "15 4 * * *", "prune-jobs")
@app.task(name="carney.prune_jobs", queue=QUEUE_MAINTENANCE, pass_context=True)
async def prune_jobs(context: JobContext, timestamp: int) -> None:
    """Delete finished procrastinate job rows older than the retention window."""
    await context.app.job_manager.delete_old_jobs(
        nb_hours=JOB_RETENTION_HOURS,
        include_failed=True,
        include_cancelled=True,
        include_aborted=True,
    )
