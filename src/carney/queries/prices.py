"""Prices for the company page's chart (UI-2): a security's bars, split-adjusted so the line is
continuous, and the company's open-market insider trades to mark on it."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from carney.db.models import (
    CorporateAction,
    Filer,
    Filing,
    FilingOwner,
    InsiderTxn,
    PriceBar,
    PriceSeries,
    Security,
)
from carney.sources.prices.adjust import split_adjusted
from carney.sources.prices.base import Action, Bar

OPEN_MARKET = ("open_market_buy", "open_market_sell")


@dataclass
class SecurityPrices:
    security: Security
    series: PriceSeries | None


@dataclass
class TradeDay:
    """Open-market trades on one day, of one side, disclosed on one day."""

    txn_date: date
    public_date: date
    side: str
    trades: int = 0
    planned: int = 0
    shares: Decimal = Decimal(0)
    value: Decimal = Decimal(0)
    insiders: list[str] = field(default_factory=list)


#: Main class first, then listed ones, then those with prices.
_SECURITY_ORDER = (
    Security.is_primary.desc(),
    Security.listed.desc(),
    (PriceSeries.status == "ok").desc().nulls_last(),
    Security.ticker,
)


def issuer_securities(session: Session, issuer_id: int) -> list[SecurityPrices]:
    """The issuer's securities, main class first, then those with prices."""
    rows = session.execute(
        select(Security, PriceSeries)
        .outerjoin(PriceSeries, PriceSeries.security_id == Security.id)
        .where(Security.issuer_id == issuer_id)
        .order_by(*_SECURITY_ORDER)
    ).all()
    return [SecurityPrices(security, series) for security, series in rows]


def default_security(securities: list[SecurityPrices]) -> SecurityPrices | None:
    """The security to price a company by: the first with prices, else the first."""
    return next(
        (s for s in securities if s.series is not None and s.series.status == "ok"),
        securities[0] if securities else None,
    )


def default_securities(session: Session, issuer_ids: set[int]) -> dict[int, SecurityPrices]:
    """``default_security`` for many issuers at once."""
    by_issuer: dict[int, list[SecurityPrices]] = defaultdict(list)
    ids = sorted(issuer_ids)
    for start in range(0, len(ids), 5000):
        for security, series in session.execute(
            select(Security, PriceSeries)
            .outerjoin(PriceSeries, PriceSeries.security_id == Security.id)
            .where(Security.issuer_id.in_(ids[start : start + 5000]))
            .order_by(Security.issuer_id, *_SECURITY_ORDER)
        ).all():
            by_issuer[security.issuer_id].append(SecurityPrices(security, series))
    return {
        issuer_id: found
        for issuer_id, securities in by_issuer.items()
        if (found := default_security(securities)) is not None
    }


def security_by_ticker(session: Session, ticker: str) -> SecurityPrices | None:
    row = session.execute(
        select(Security, PriceSeries)
        .outerjoin(PriceSeries, PriceSeries.security_id == Security.id)
        .where(Security.ticker == ticker)
    ).first()
    return SecurityPrices(row[0], row[1]) if row else None


def splits(session: Session, security_id: int) -> list[Action]:
    return [
        Action(d, "split", value)
        for d, value in session.execute(
            select(CorporateAction.date, CorporateAction.value)
            .where(CorporateAction.security_id == security_id, CorporateAction.kind == "split")
            .order_by(CorporateAction.date)
        ).all()
    ]


def chart_bars(session: Session, security_id: int, *, since: date | None = None) -> list[Bar]:
    """Daily bars adjusted for every split since, so the line has no split cliffs."""
    stmt = select(
        PriceBar.date, PriceBar.open, PriceBar.high, PriceBar.low, PriceBar.close, PriceBar.volume
    ).where(PriceBar.security_id == security_id)
    if since is not None:
        stmt = stmt.where(PriceBar.date >= since)
    bars = [Bar(*row) for row in session.execute(stmt.order_by(PriceBar.date)).all()]
    return split_adjusted(bars, splits(session, security_id))


def trade_days(session: Session, issuer_id: int) -> list[TradeDay]:
    """The issuer's open-market purchases and sales (current filing versions, non-derivative),
    grouped by trade date, side and public date."""
    rows = session.execute(
        select(
            InsiderTxn.txn_date,
            InsiderTxn.public_date,
            InsiderTxn.trade_type,
            InsiderTxn.is_10b5_1,
            InsiderTxn.shares,
            InsiderTxn.value,
            InsiderTxn.filing_id,
        )
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .where(
            InsiderTxn.issuer_id == issuer_id,
            InsiderTxn.trade_type.in_(OPEN_MARKET),
            InsiderTxn.is_derivative.is_(False),
            InsiderTxn.txn_date.is_not(None),
            Filing.superseded_by_id.is_(None),
        )
    ).all()
    owners: dict[int, list[str]] = defaultdict(list)
    filing_ids = sorted({row.filing_id for row in rows})
    for start in range(0, len(filing_ids), 5000):
        for filing_id, name in session.execute(
            select(FilingOwner.filing_id, Filer.name)
            .join(Filer, Filer.id == FilingOwner.filer_id)
            .where(FilingOwner.filing_id.in_(filing_ids[start : start + 5000]))
            .order_by(Filer.name)
        ).all():
            owners[filing_id].append(name)

    days: dict[tuple[date, date, str], TradeDay] = {}
    for row in rows:
        side = "buy" if row.trade_type == "open_market_buy" else "sell"
        key = (row.txn_date, row.public_date, side)
        day = days.get(key)
        if day is None:
            day = days[key] = TradeDay(row.txn_date, row.public_date, side)
        day.trades += 1
        day.planned += int(row.is_10b5_1)
        day.shares += row.shares or 0
        day.value += row.value or 0
        for name in owners[row.filing_id]:
            if name not in day.insiders:
                day.insiders.append(name)
    return sorted(days.values(), key=lambda d: (d.txn_date, d.public_date, d.side))
