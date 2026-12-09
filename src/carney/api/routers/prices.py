"""Prices for the company page (UI-2): the chart's bars and the insider trades marked on it."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from carney.api.deps import DbSession
from carney.queries import entities, members, notices, stakes
from carney.queries import prices as queries
from carney.sources.prices.base import round_price
from carney.sources.sec.edgar import EASTERN

router = APIRouter(tags=["prices"])


class SecurityPrices(BaseModel):
    """A security and what is known about its price history (PX-3, PX-4)."""

    ticker: str
    name: str | None
    exchange: str | None
    #: In SEC's current list of tickers.
    listed: bool
    #: The company's main share class.
    is_primary: bool
    #: ok | no_data (no provider has prices) | failed | null (not fetched yet)
    status: str | None
    provider: str | None
    first_date: date | None
    last_date: date | None
    bars: int
    flagged_bars: int
    attempted_at: datetime | None
    #: Open-market trades in filings compared with the day's range, and how many fell outside.
    trades_checked: int
    trades_off: int
    #: Most filing prices fall outside the day's range: probably another security's prices.
    mismatch: bool

    @classmethod
    def of(cls, found: queries.SecurityPrices) -> SecurityPrices:
        s, series = found.security, found.series
        return cls(
            ticker=s.ticker,
            name=s.name,
            exchange=s.exchange,
            listed=s.listed,
            is_primary=s.is_primary,
            status=series.status if series else None,
            provider=series.provider if series else None,
            first_date=series.first_date if series else None,
            last_date=series.last_date if series else None,
            bars=series.bars if series else 0,
            flagged_bars=series.flagged_bars if series else 0,
            attempted_at=series.attempted_at if series else None,
            trades_checked=series.trades_checked if series else 0,
            trades_off=series.trades_off if series else 0,
            mismatch=series.mismatch if series else False,
        )


class ChartBar(BaseModel):
    """One day, adjusted for later splits."""

    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: int | None


class ChartSplit(BaseModel):
    date: date
    #: New shares per old share.
    ratio: float


class TradeDay(BaseModel):
    """Open-market trades of one side on one day, disclosed on one day."""

    txn_date: date
    public_date: date
    side: Literal["buy", "sell"]
    trades: int
    #: Trades made under a Rule 10b5-1 plan.
    planned: int
    shares: float
    #: Dollar value (trades with an implausible price count for nothing).
    value: float
    insiders: list[str]


class ChartEvent(BaseModel):
    """Another disclosure about the company, marked on the chart: a member of Congress's trade
    report, a 5% holder's Schedule 13D or 13G, or an affiliate's Form 144 notice of a proposed
    sale."""

    #: congress | stake | notice
    kind: Literal["congress", "stake", "notice"]
    #: When it happened (the trade date; a stake's event date, else its filing date).
    date: date
    #: When it became public (the report's filing date).
    public_date: date
    #: Congress: buy or sell. Stakes: buy when the stake grew or is new, sell when it shrank.
    side: Literal["buy", "sell"] | None
    #: Who: the member's or the holder's name.
    who: str
    #: The member (Bioguide ID or id) or the holder (CIK), for a link.
    ref: str | None
    #: A range for Congress amounts (CG-3): high is None when open-ended.
    amount_low: int | None = None
    amount_high: int | None = None
    rows: int = 1
    url: str | None
    #: Stakes: 13D or 13G, the percent of class, and the holder's previous percent.
    schedule: str | None = None
    percent: float | None = None
    prev_percent: float | None = None
    #: Form 144: shares and value to be sold, and whether a Form 4 sale followed (matched,
    #: partial, open or expired).
    shares: float | None = None
    value: float | None = None
    status: str | None = None


class IssuerChart(BaseModel):
    """The company's securities, the bars of the one shown, its open-market insider trades and
    other disclosures (Congress trades)."""

    securities: list[SecurityPrices]
    #: The security the bars belong to (the main class unless ``ticker`` asked otherwise).
    security: SecurityPrices | None
    bars: list[ChartBar]
    splits: list[ChartSplit]
    trades: list[TradeDay]
    events: list[ChartEvent]


@router.get("/issuers/{cik}/chart", response_model=IssuerChart)
def issuer_chart(
    db: DbSession,
    cik: str,
    ticker: str | None = None,
    since: date | None = None,
    trades: bool = Query(True, description="Include the open-market insider trades"),
) -> IssuerChart:
    """Daily prices, split-adjusted, with the company's open-market insider trades and members'
    trade reports (UI-2)."""
    issuer = entities.find_issuer(db, cik)
    if issuer is None:
        raise HTTPException(status_code=404, detail="No such company")
    securities = queries.issuer_securities(db, issuer.id)
    shown = next((s for s in securities if s.security.ticker == ticker), None)
    if ticker is not None and shown is None:
        raise HTTPException(status_code=404, detail=f"{ticker} is not a security of this company")
    if shown is None:
        shown = queries.default_security(securities)
    bars = (
        queries.chart_bars(db, shown.security.id, since=since)
        if shown is not None and shown.series is not None and shown.series.status == "ok"
        else []
    )
    return IssuerChart(
        securities=[SecurityPrices.of(s) for s in securities],
        security=SecurityPrices.of(shown) if shown else None,
        bars=[
            ChartBar(
                date=b.date,
                open=None if b.open is None else round_price(b.open),
                high=None if b.high is None else round_price(b.high),
                low=None if b.low is None else round_price(b.low),
                close=round_price(b.close),
                volume=b.volume,
            )
            for b in bars
        ],
        splits=[
            ChartSplit(date=a.date, ratio=a.value)
            for a in (queries.splits(db, shown.security.id) if shown else [])
        ],
        trades=[
            TradeDay(
                txn_date=d.txn_date,
                public_date=d.public_date,
                side=d.side,  # type: ignore[arg-type]
                trades=d.trades,
                planned=d.planned,
                shares=float(d.shares),
                value=float(d.value),
                insiders=d.insiders,
            )
            for d in (queries.trade_days(db, issuer.id) if trades else [])
        ],
        events=[
            ChartEvent(
                kind="congress",
                date=e.first_txn,
                public_date=e.filing.public_date,
                side=e.side,  # type: ignore[arg-type]
                who=e.politician.full_name,
                ref=e.politician.bioguide_id or str(e.politician.id),
                amount_low=e.low,
                amount_high=e.high,
                rows=e.rows,
                url=e.filing.url,
            )
            for e in (members.issuer_congress_events(db, issuer.id) if trades else [])
        ]
        + [_stake_event(e) for e in (stakes.issuer_stake_events(db, issuer.id) if trades else [])]
        + [
            _notice_event(r)
            for r in (notices.issuer_notice_events(db, issuer.id, _today()) if trades else [])
        ],
    )


def _today() -> date:
    return datetime.now(EASTERN).date()


def _notice_event(r: notices.NoticeRow) -> ChartEvent:
    """A notice is plotted at its approximate sale date (or filing date), as a proposed sale."""
    n = r.notice
    return ChartEvent(
        kind="notice",
        date=min(n.approx_sale_date or n.public_date, n.public_date),
        public_date=n.public_date,
        side="sell",
        who=n.seller_name or (r.seller.name if r.seller else "Unknown seller"),
        ref=r.seller.cik if r.seller else None,
        url=r.filing.url,
        shares=None if n.shares is None else float(n.shares),
        value=None if n.value is None else float(n.value),
        status=r.status,
    )


def _stake_event(e: stakes.StakeEvent) -> ChartEvent:
    percent = None if e.stake.percent is None else float(e.stake.percent)
    prev = None if e.prev_percent is None else float(e.prev_percent)
    side: Literal["buy", "sell"] | None = None
    if percent is not None and prev is not None:
        side = "sell" if percent < prev else "buy" if percent > prev else None
    elif percent is not None and not e.filing.form_type.endswith("/A"):
        # A first filing: a new stake.
        side = "buy"
    return ChartEvent(
        kind="stake",
        date=min(e.stake.event_date or e.filing.public_date, e.filing.public_date),
        public_date=e.filing.public_date,
        side=side,
        who=e.holder,
        ref=e.holder_cik,
        url=e.filing.url,
        schedule=e.stake.schedule,
        percent=percent,
        prev_percent=prev,
    )
