"""Congress jobs (CG-1, CG-7, ING-1): members, and each chamber's reports daily.

Like the SEC jobs, each opens an ``ingest_run`` for the status page, stops at its next heartbeat
when cancelled, and resumes where it left off when run again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from procrastinate import JobContext
from procrastinate.exceptions import JobAborted

from carney.config import get_settings
from carney.db.engine import get_engine
from carney.ingest.runs import Run, RunCancelled, start_run
from carney.jobs.app import QUEUE_INGEST, app
from carney.jobs.sec import job_lock
from carney.sources.congress import members
from carney.sources.congress.context import CongressContext, open_congress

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
