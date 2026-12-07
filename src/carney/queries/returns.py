"""Returns after an insider's open-market trades (UI-3).

An event is one filing's open-market purchases, or its sales, of shares (not derivatives), from
the current version of the filing. All of a filing's trades became public at the same moment, so
they share an entry. Each company is priced by its main security with prices, as on the company
page's chart, whichever class of shares was traded.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from carney.analytics.returns import (
    HORIZONS,
    Day,
    EventReturns,
    Series,
    earliest_entry,
    forward_returns,
    no_prices,
)
from carney.db.models import Filing, FilingOwner, InsiderTxn, Issuer, PriceBar
from carney.queries.prices import (
    OPEN_MARKET,
    SecurityPrices,
    default_securities,
    security_by_ticker,
)


@dataclass
class TradeEvent:
    filing_id: int
    accession: str
    url: str | None
    issuer_id: int
    public_date: date
    accepted_at: datetime | None
    side: str
    first_txn_date: date | None
    last_txn_date: date | None
    trades: int
    planned: int
    shares: Decimal
    value: Decimal
    #: Shares of the trades that have a value, for the average price.
    valued_shares: Decimal

    @property
    def price(self) -> Decimal | None:
        return self.value / self.valued_shares if self.valued_shares else None

    @property
    def all_planned(self) -> bool:
        return self.planned == self.trades


@dataclass
class EventWithReturns:
    event: TradeEvent
    issuer: Issuer
    priced_by: SecurityPrices | None
    returns: EventReturns

    @property
    def mismatch(self) -> bool:
        """The prices probably belong to another security (most filing prices are off them)."""
        series = self.priced_by.series if self.priced_by else None
        return bool(series and series.mismatch)


@dataclass
class FilerReturns:
    #: The benchmark's ticker, or None when carney has no prices for it.
    benchmark: str | None
    events: list[EventWithReturns]


def filer_trade_events(session: Session, filer_id: int) -> list[TradeEvent]:
    """The filer's open-market purchases and sales of shares, one event per filing and side,
    latest disclosure first."""
    valued = case((InsiderTxn.value.is_not(None), InsiderTxn.shares))
    rows = session.execute(
        select(
            Filing.id,
            Filing.accession,
            Filing.url,
            InsiderTxn.issuer_id,
            Filing.public_date,
            Filing.accepted_at,
            InsiderTxn.trade_type,
            func.min(InsiderTxn.txn_date),
            func.max(InsiderTxn.txn_date),
            func.count(),
            func.count().filter(InsiderTxn.is_10b5_1),
            func.coalesce(func.sum(InsiderTxn.shares), 0),
            func.coalesce(func.sum(InsiderTxn.value), 0),
            func.coalesce(func.sum(valued), 0),
        )
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .join(FilingOwner, FilingOwner.filing_id == Filing.id)
        .where(
            FilingOwner.filer_id == filer_id,
            InsiderTxn.trade_type.in_(OPEN_MARKET),
            InsiderTxn.is_derivative.is_(False),
            Filing.superseded_by_id.is_(None),
        )
        .group_by(Filing.id, InsiderTxn.issuer_id, InsiderTxn.trade_type)
        .order_by(Filing.public_date.desc(), Filing.id.desc(), InsiderTxn.trade_type)
    ).all()
    return [
        TradeEvent(
            filing_id=row[0],
            accession=row[1],
            url=row[2],
            issuer_id=row[3],
            public_date=row[4],
            accepted_at=row[5],
            side="buy" if row[6] == "open_market_buy" else "sell",
            first_txn_date=row[7],
            last_txn_date=row[8],
            trades=row[9],
            planned=row[10],
            shares=row[11],
            value=row[12],
            valued_shares=row[13],
        )
        for row in rows
    ]


def load_series(session: Session, starts: dict[int, date]) -> dict[int, Series]:
    """Each security's trading days from its start date on."""
    days: dict[int, list[Day]] = defaultdict(list)
    items = sorted(starts.items())
    for start in range(0, len(items), 200):
        chunk = items[start : start + 200]
        for security_id, *bar in session.execute(
            select(
                PriceBar.security_id,
                PriceBar.date,
                PriceBar.open,
                PriceBar.close,
                PriceBar.adj_close,
            )
            .where(or_(*(and_(PriceBar.security_id == s, PriceBar.date >= d) for s, d in chunk)))
            .order_by(PriceBar.security_id, PriceBar.date)
        ).all():
            days[security_id].append(Day(*bar))
    return {security_id: Series(days[security_id]) for security_id, _ in items}


def filer_returns(
    session: Session,
    filer_id: int,
    *,
    benchmark: str | None,
    horizons: Sequence[int] = HORIZONS,
) -> FilerReturns:
    """Returns after each of the filer's open-market trades, raw and against ``benchmark``."""
    events = filer_trade_events(session, filer_id)
    issuers = {
        i.id: i
        for i in session.scalars(
            select(Issuer).where(Issuer.id.in_(sorted({e.issuer_id for e in events})))
        )
    }
    securities = default_securities(session, set(issuers))
    entries = {e.filing_id: earliest_entry(e.public_date, e.accepted_at) for e in events}

    starts: dict[int, date] = {}
    for e in events:
        found = securities.get(e.issuer_id)
        if found is None or found.series is None or found.series.status != "ok":
            continue
        sid = found.security.id
        starts[sid] = min(starts.get(sid, entries[e.filing_id]), entries[e.filing_id])
    bench = security_by_ticker(session, benchmark) if benchmark else None
    if bench is not None and (bench.series is None or bench.series.status != "ok"):
        bench = None
    if bench is not None and starts:
        starts[bench.security.id] = min(starts.values())
    series = load_series(session, starts)
    bench_series = series.get(bench.security.id) if bench else None
    if bench_series is not None and len(bench_series) == 0:
        bench_series = None
    market_last = bench_series.last_date if bench_series else None

    out = []
    for e in events:
        found = securities.get(e.issuer_id)
        own = series.get(found.security.id) if found else None
        returns = (
            forward_returns(
                own,
                entries[e.filing_id],
                benchmark=bench_series,
                market_last=market_last,
                horizons=horizons,
            )
            if own is not None
            else no_prices(horizons)
        )
        out.append(EventWithReturns(e, issuers[e.issuer_id], found, returns))
    return FilerReturns(benchmark=bench.security.ticker if bench else None, events=out)
