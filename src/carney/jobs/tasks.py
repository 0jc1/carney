"""Background tasks. Every task module must be imported here so workers can find it."""

from __future__ import annotations

from procrastinate import JobContext

from carney.jobs.app import QUEUE_MAINTENANCE, app, scheduled

#: Finished job records are pruned after this long; ``ingest_run`` keeps the durable history.
JOB_RETENTION_HOURS = 24 * 30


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
