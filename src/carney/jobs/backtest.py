"""Backtest jobs (BT-13): one job per run, on the analysis queue."""

from __future__ import annotations

from procrastinate import JobContext
from procrastinate.exceptions import JobAborted

from carney.backtest import runner
from carney.config import get_settings
from carney.db.engine import get_engine
from carney.ingest.runs import RunCancelled
from carney.jobs.app import QUEUE_ANALYSIS, app


@app.task(name=runner.TASK, queue=QUEUE_ANALYSIS, pass_context=True)
def run(context: JobContext, run_id: int, triggered_by: str = "ui") -> None:
    """Execute a queued backtest. Cancelling the job, or the run, stops it at its next progress
    report."""
    try:
        runner.execute(get_engine(), get_settings(), run_id, should_stop=context.should_abort)
    except RunCancelled as exc:
        raise JobAborted(str(exc)) from exc
