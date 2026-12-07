"""Returns after an insider's open-market trades, for the insider page (UI-3)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from carney.analytics.returns import HORIZONS, summarize
from carney.api.deps import DbSession, SettingsDep
from carney.api.schemas import IssuerRef
from carney.queries import entities
from carney.queries import returns as queries
from carney.sources.prices.base import round_price

router = APIRouter(tags=["returns"])

Side = Literal["buy", "sell"]


class HorizonReturn(BaseModel):
    #: Trading days, counting the entry day.
    days: int
    #: ok | pending (not that many trading days yet) | ended (the price series stops first) |
    #: no_prices (no entry price)
    status: str
    exit_date: date | None
    #: Total return from the entry open to the exit close, as a fraction (0.05 is 5%).
    ret: float | None
    #: The benchmark's return over the same days, and the difference.
    benchmark: float | None
    excess: float | None


class TradeReturns(BaseModel):
    """One filing's open-market purchases (or sales) of shares, and the returns after it."""

    issuer: IssuerRef
    #: The security the returns are measured on.
    ticker: str | None
    #: Most filing prices fall outside that security's daily range: probably the wrong prices.
    mismatch: bool
    accession: str
    url: str | None
    public_date: date
    accepted_at: datetime | None
    side: Side
    first_txn_date: date | None
    last_txn_date: date | None
    trades: int
    #: Trades made under a Rule 10b5-1 plan.
    planned: int
    shares: float
    value: float
    #: Average price of the trades with a value.
    price: float | None
    #: ok | pending (no trading day since) | no_prices
    status: str
    #: The first open after the filing was public, and its price as traded.
    entry_date: date | None
    entry_price: float | None
    returns: list[HorizonReturn]


class ReturnStats(BaseModel):
    count: int
    mean: float | None
    median: float | None
    stderr: float | None
    #: Share of the returns above zero.
    positive: float | None


class ReturnSummary(BaseModel):
    """Returns after one side's trades at one horizon (AN-5)."""

    side: Side
    days: int
    ret: ReturnStats
    excess: ReturnStats


class FilerReturns(BaseModel):
    benchmark: str | None
    #: The benchmarks that can be chosen (configured in ``[prices] benchmarks``).
    benchmarks: list[str]
    horizons: list[int]
    include_planned: bool
    events: list[TradeReturns]
    #: Leaves out trades all made under a 10b5-1 plan (unless ``include_planned``) and trades
    #: priced by a security whose prices don't match the filings.
    summary: list[ReturnSummary]


def _rounded(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(value, digits)


def _stats(values: list[float]) -> ReturnStats:
    s = summarize(values)
    return ReturnStats(
        count=s.count,
        mean=_rounded(s.mean),
        median=_rounded(s.median),
        stderr=_rounded(s.stderr),
        positive=_rounded(s.positive, 4),
    )


@router.get("/filers/{cik}/returns", response_model=FilerReturns)
def filer_returns(
    db: DbSession,
    settings: SettingsDep,
    cik: str,
    benchmark: str | None = Query(None, description="One of the configured benchmarks"),
    include_planned: bool = Query(False, description="Count 10b5-1 plan trades in the summary"),
) -> FilerReturns:
    """Returns after each of the insider's open-market purchases and sales (UI-3)."""
    filer = entities.find_filer(db, cik)
    if filer is None:
        raise HTTPException(status_code=404, detail="No insider with this CIK")
    benchmarks = settings.prices.benchmarks
    chosen = benchmark.upper() if benchmark else (benchmarks[0] if benchmarks else None)
    if chosen is not None and chosen not in benchmarks:
        raise HTTPException(
            status_code=422, detail=f"benchmark must be one of {', '.join(benchmarks)}"
        )
    found = queries.filer_returns(db, filer.id, benchmark=chosen, horizons=HORIZONS)

    events = []
    by_side: dict[tuple[str, int], tuple[list[float], list[float]]] = {
        (side, h): ([], []) for side in ("buy", "sell") for h in HORIZONS
    }
    for item in found.events:
        e, r = item.event, item.returns
        counted = (include_planned or not e.all_planned) and not item.mismatch
        for h in r.horizons:
            if counted and h.ret is not None:
                rets, excesses = by_side[(e.side, h.days)]
                rets.append(h.ret)
                if h.excess is not None:
                    excesses.append(h.excess)
        price = e.price
        events.append(
            TradeReturns(
                issuer=IssuerRef.of(item.issuer),
                ticker=item.priced_by.security.ticker if item.priced_by else None,
                mismatch=item.mismatch,
                accession=e.accession,
                url=e.url,
                public_date=e.public_date,
                accepted_at=e.accepted_at,
                side=e.side,  # type: ignore[arg-type]
                first_txn_date=e.first_txn_date,
                last_txn_date=e.last_txn_date,
                trades=e.trades,
                planned=e.planned,
                shares=float(e.shares),
                value=float(e.value),
                price=None if price is None else round_price(float(price)),
                status=r.status,
                entry_date=r.entry_date,
                entry_price=None if r.entry_price is None else round_price(r.entry_price),
                returns=[
                    HorizonReturn(
                        days=h.days,
                        status=h.status,
                        exit_date=h.exit_date,
                        ret=_rounded(h.ret),
                        benchmark=_rounded(h.benchmark),
                        excess=_rounded(h.excess),
                    )
                    for h in r.horizons
                ],
            )
        )
    return FilerReturns(
        benchmark=found.benchmark,
        benchmarks=benchmarks,
        horizons=list(HORIZONS),
        include_planned=include_planned,
        events=events,
        summary=[
            ReturnSummary(side=side, days=h, ret=_stats(rets), excess=_stats(excesses))  # type: ignore[arg-type]
            for (side, h), (rets, excesses) in by_side.items()
        ],
    )
