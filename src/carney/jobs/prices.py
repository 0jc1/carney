"""Price jobs (PX-1, ING-1): nightly after the US close, or on demand."""

from __future__ import annotations

from procrastinate import JobContext
from procrastinate.exceptions import JobAborted

from carney.config import get_settings
from carney.db.engine import get_engine
from carney.ingest.runs import RunCancelled, start_run
from carney.jobs.app import QUEUE_PRICES, app, scheduled
from carney.sources.prices import ingest as prices


@scheduled(lambda s: s.schedules.prices_nightly, "prices-nightly")
@app.task(
    name="carney.prices.update",
    queue=QUEUE_PRICES,
    pass_context=True,
    lock="carney.prices.update",
    queueing_lock="carney.prices.update",
)
def update(
    context: JobContext,
    timestamp: int | None = None,
    tickers: list[str] | None = None,
    full: bool = False,
    triggered_by: str = "schedule",
) -> None:
    """Daily prices, splits and dividends for every disclosed security and the benchmarks."""
    settings = get_settings()
    engine = get_engine()
    try:
        with (
            prices.open_prices(settings, engine) as ctx,
            start_run(
                engine,
                source=prices.SOURCE,
                kind="nightly" if triggered_by == "schedule" else "update",
                triggered_by=triggered_by,
                params={"tickers": tickers, "full": full},
                job_id=context.job.id,
                should_stop=context.should_abort,
            ) as run,
        ):
            prices.update_prices(ctx, run, tickers=tickers, full=full)
    except RunCancelled as exc:
        raise JobAborted(str(exc)) from exc
