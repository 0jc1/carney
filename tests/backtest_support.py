"""Synthetic prices and decisions for backtest tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from carney.analytics.returns import Day
from carney.backtest.interface import Decision, Item
from carney.backtest.prices import Bars, PriceBook

MONDAY = date(2025, 3, 3)


def weekdays(start: date, count: int) -> list[date]:
    days, d = [], start
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def flat(price: float, count: int) -> list[tuple[float, float]]:
    return [(price, price)] * count


def book(
    calendar: Sequence[date],
    prices: Mapping[int, Sequence[tuple[float, float] | tuple[float, float, float] | None]],
) -> PriceBook:
    """A price book over ``calendar``: for each security, one (open, close) or (open, close,
    adj_close) per calendar day, or None for a day without a bar; a shorter list stops early."""
    bars = {}
    for sid, rows in prices.items():
        days = []
        for d, row in zip(calendar, rows, strict=False):
            if row is None:
                continue
            o, c, *adj = row
            days.append(Day(d, o, c, adj[0] if adj else c))
        bars[sid] = Bars.from_days(days)
    return PriceBook(bars, calendar)


def opening(
    public: date,
    *sids: int,
    accepted: datetime | None = None,
    values: Sequence[float] | None = None,
    ref: str | None = None,
) -> Decision:
    return Decision(
        public_date=public,
        accepted_at=accepted,
        kind="open",
        items=tuple(
            Item(security_id=s, value=values[i] if values else 0.0, label=f"S{s}")
            for i, s in enumerate(sids)
        ),
        ref=ref,
    )


def target(
    public: date,
    weights: Mapping[int | None, float],
    *,
    as_of: date | None = None,
    normalize: bool = False,
    skip: Mapping[int | None, str] | None = None,
) -> Decision:
    return Decision(
        public_date=public,
        accepted_at=None,
        kind="target",
        items=tuple(
            Item(
                security_id=s,
                weight=w,
                value=w * 1000,
                label=f"S{s}",
                skip=(skip or {}).get(s),
            )
            for s, w in weights.items()
        ),
        as_of=as_of,
        normalize=normalize,
    )


def add_priced(
    session,
    ticker: str,
    days: Sequence[date],
    prices: Sequence[tuple[float, float]],
    *,
    status: str = "ok",
    mismatch: bool = False,
    issuer_id: int | None = None,
) -> int:
    """A security with a price series and one bar per (open, close) on ``days``."""
    from sqlalchemy import func

    from carney.db.models import PriceBar, PriceSeries, Security

    security = Security(
        ticker=ticker, issuer_id=issuer_id, ticker_source="config", listed=True, name=ticker
    )
    session.add(security)
    session.flush()
    session.add(
        PriceSeries(
            security_id=security.id,
            status=status,
            provider="test",
            first_date=days[0] if prices else None,
            last_date=days[len(prices) - 1] if prices else None,
            bars=len(prices),
            attempted_at=func.now(),
            mismatch=mismatch,
        )
    )
    session.add_all(
        PriceBar(
            security_id=security.id,
            date=d,
            open=o,
            close=c,
            adj_close=c,
            provider="test",
        )
        for d, (o, c) in zip(days, prices, strict=False)
    )
    session.flush()
    return security.id
