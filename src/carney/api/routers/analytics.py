"""Returns after any filtered set of insider events (AN-5)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from carney.analytics import events as analytics
from carney.analytics.returns import HORIZONS, Stats
from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.insider import FeedFilterQuery
from carney.api.routers.returns import ReturnStats

router = APIRouter(prefix="/analytics", tags=["analytics"])

#: Longest horizon, in trading days (about ten years).
MAX_HORIZON = 2520


class EventReturnsQuery(FeedFilterQuery):
    """The feed's filters, a benchmark and the horizons."""

    benchmark: str | None = Field(default=None, description="One of the configured benchmarks")
    horizon: list[Annotated[int, Field(ge=1, le=MAX_HORIZON)]] = Field(
        default=[],
        description="Trading days after the entry, counting the entry day (default 5, 20, 60, "
        "120); repeat for several",
        max_length=12,
    )


class EventOutcomes(BaseModel):
    """What became of the events: measured, or why not."""

    #: Measured from an entry price.
    ok: int
    #: No trading day since the entry date yet.
    pending: int
    #: No price history, or none near the entry date.
    no_prices: int
    #: The company has no security.
    unresolved: int
    #: Its prices probably belong to another security (left out of the summary).
    mismatch: int


class EventSummary(BaseModel):
    """Returns after one trade type's events at one horizon."""

    trade_type: str | None
    #: Trading days, counting the entry day.
    days: int
    #: Total return from the entry open to the close ``days`` trading days later.
    ret: ReturnStats
    #: The return minus the benchmark's over the same days.
    excess: ReturnStats
    #: Events not that many trading days old yet.
    pending: int
    #: Events whose prices stop before the horizon (delisted, or no longer fetched).
    ended: int


class EventReturns(BaseModel):
    benchmark: str | None
    benchmarks: list[str]
    horizons: list[int]
    #: Events found (one filing's matching trades of one type in one company).
    events: int
    #: More events matched than ``max_events``: only the latest were measured.
    capped: bool
    max_events: int
    outcomes: EventOutcomes
    summary: list[EventSummary]


@router.get("/event-returns", response_model=EventReturns)
def event_returns(
    db: DbSession, settings: SettingsDep, query: Annotated[EventReturnsQuery, Query()]
) -> EventReturns:
    """Forward returns after the feed's events matching the filters, from the first open after
    each filing was public, raw and against a benchmark (AN-5)."""
    benchmarks = settings.prices.benchmarks
    chosen = query.benchmark.upper() if query.benchmark else (benchmarks[0] if benchmarks else None)
    if chosen is not None and chosen not in benchmarks:
        raise HTTPException(
            status_code=422, detail=f"benchmark must be one of {', '.join(benchmarks)}"
        )
    if query.since and query.until and query.since > query.until:
        raise HTTPException(status_code=422, detail="since must not be after until")
    horizons = sorted(set(query.horizon)) or list(HORIZONS)
    try:
        found, capped = analytics.find_events(db, query.to_filter(), limit=analytics.MAX_EVENTS)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report = analytics.measure(db, found, benchmark=chosen, horizons=horizons, capped=capped)
    return EventReturns(
        benchmark=report.benchmark,
        benchmarks=benchmarks,
        horizons=report.horizons,
        events=len(found),
        capped=capped,
        max_events=analytics.MAX_EVENTS,
        outcomes=EventOutcomes(**report.outcomes),
        summary=[
            EventSummary(
                trade_type=s.trade_type,
                days=s.days,
                ret=_stats_of(s.ret),
                excess=_stats_of(s.excess),
                pending=s.pending,
                ended=s.ended,
            )
            for s in report.summary
        ],
    )


def _stats_of(stats: Stats) -> ReturnStats:
    def r(value: float | None, digits: int = 6) -> float | None:
        return None if value is None else round(value, digits)

    return ReturnStats(
        count=stats.count,
        mean=r(stats.mean),
        median=r(stats.median),
        stderr=r(stats.stderr),
        positive=r(stats.positive, 4),
    )
