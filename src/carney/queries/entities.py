"""Company and insider pages (UI-2, UI-3): reporting relationships and trading summaries.

A *relationship* is a filer reporting on an issuer. Its roles are those of the filer's latest
current filing for that issuer; counts cover every current filing loaded. Open-market trades in
a jointly filed report count for each of its owners, since each of them reported it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, FilingOwner, InsiderTxn, Issuer, IssuerTicker
from carney.sources.sec.ownership.classify import OPEN_MARKET_BUY, OPEN_MARKET_SELL
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS

ACTIVITY_WINDOWS = (90, 365)


@dataclass
class TradeTotals:
    trades: int = 0
    value: Decimal | None = None
    #: Of which made under a Rule 10b5-1 plan.
    planned: int = 0
    last_date: date | None = None


@dataclass
class Relationship:
    issuer: Issuer
    filer: Filer
    #: Roles as of the latest filing.
    roles: FilingOwner
    filings: int
    first_public_date: date
    last_public_date: date
    buys: TradeTotals
    sells: TradeTotals


@dataclass
class ActivityWindow:
    days: int
    buys: TradeTotals
    sells: TradeTotals
    buyers: int
    sellers: int


def _cik(value: str) -> str | None:
    return value.zfill(10) if value.isdigit() and len(value) <= 10 else None


def find_issuer(session: Session, cik: str) -> Issuer | None:
    padded = _cik(cik)
    if padded is None:
        return None
    return session.scalars(select(Issuer).where(Issuer.cik == padded)).first()


def find_filer(session: Session, cik: str) -> Filer | None:
    padded = _cik(cik)
    if padded is None:
        return None
    return session.scalars(select(Filer).where(Filer.cik == padded)).first()


def issuer_tickers(session: Session, issuer_id: int) -> list[IssuerTicker]:
    return list(
        session.scalars(
            select(IssuerTicker)
            .where(IssuerTicker.issuer_id == issuer_id)
            .order_by(IssuerTicker.last_seen.desc(), IssuerTicker.ticker)
        )
    )


def latest_public_date(
    session: Session, *, issuer_id: int | None = None, filer_id: int | None = None
) -> date | None:
    """The latest insider filing (Forms 3, 4, 5) of the issuer, or by the filer."""
    stmt = select(func.max(Filing.public_date)).where(
        Filing.superseded_by_id.is_(None), Filing.form_type.in_(sorted(OWNERSHIP_FORMS))
    )
    if issuer_id is not None:
        stmt = stmt.where(Filing.issuer_id == issuer_id)
    if filer_id is not None:
        stmt = stmt.where(
            Filing.id.in_(select(FilingOwner.filing_id).where(FilingOwner.filer_id == filer_id))
        )
    return session.scalar(stmt)


def relationships(
    session: Session, *, issuer_id: int | None = None, filer_id: int | None = None
) -> list[Relationship]:
    """Every filer reporting on ``issuer_id``, or every issuer ``filer_id`` reports on."""
    if (issuer_id is None) == (filer_id is None):
        raise ValueError("give exactly one of issuer_id and filer_id")
    scope: Any = (
        Filing.issuer_id == issuer_id if issuer_id is not None else FilingOwner.filer_id == filer_id
    )
    window: dict[str, Any] = {"partition_by": (Filing.issuer_id, FilingOwner.filer_id)}
    latest = session.execute(
        select(
            FilingOwner,
            Filing.issuer_id,
            func.count().over(**window),
            func.min(Filing.public_date).over(**window),
            func.max(Filing.public_date).over(**window),
        )
        .join(Filing, Filing.id == FilingOwner.filing_id)
        .where(scope, Filing.superseded_by_id.is_(None), Filing.issuer_id.is_not(None))
        .ext(distinct_on(Filing.issuer_id, FilingOwner.filer_id))
        .order_by(
            Filing.issuer_id, FilingOwner.filer_id, Filing.public_date.desc(), Filing.id.desc()
        )
    ).all()
    totals = _trade_totals(session, scope)
    issuers = _by_id(session, Issuer, {row[1] for row in latest})
    filers = _by_id(session, Filer, {row[0].filer_id for row in latest})
    found = []
    for owner, owner_issuer_id, filings, first, last in latest:
        key = (owner_issuer_id, owner.filer_id)
        found.append(
            Relationship(
                issuer=issuers[owner_issuer_id],
                filer=filers[owner.filer_id],
                roles=owner,
                filings=filings,
                first_public_date=first,
                last_public_date=last,
                buys=totals.get((*key, OPEN_MARKET_BUY), TradeTotals()),
                sells=totals.get((*key, OPEN_MARKET_SELL), TradeTotals()),
            )
        )
    found.sort(key=lambda r: (r.last_public_date, r.filings), reverse=True)
    return found


def _trade_totals(session: Session, scope: Any) -> dict[tuple[int, int, str], TradeTotals]:
    rows = session.execute(
        select(
            InsiderTxn.issuer_id,
            FilingOwner.filer_id,
            InsiderTxn.trade_type,
            func.count(),
            func.sum(InsiderTxn.value),
            func.count().filter(InsiderTxn.is_10b5_1),
            func.max(InsiderTxn.txn_date),
        )
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .join(FilingOwner, FilingOwner.filing_id == InsiderTxn.filing_id)
        .where(
            scope,
            Filing.superseded_by_id.is_(None),
            InsiderTxn.trade_type.in_([OPEN_MARKET_BUY, OPEN_MARKET_SELL]),
        )
        .group_by(InsiderTxn.issuer_id, FilingOwner.filer_id, InsiderTxn.trade_type)
    ).all()
    return {
        (issuer_id, filer_id, trade_type): TradeTotals(trades, value, planned, last)
        for issuer_id, filer_id, trade_type, trades, value, planned, last in rows
    }


def _by_id(session: Session, model: Any, ids: set[int]) -> dict[int, Any]:
    if not ids:
        return {}
    return {obj.id: obj for obj in session.scalars(select(model).where(model.id.in_(ids)))}


def issuer_activity(
    session: Session, issuer_id: int, *, today: date, windows: Sequence[int] = ACTIVITY_WINDOWS
) -> list[ActivityWindow]:
    """Open-market buying and selling over recent windows, by public date."""
    starts = {days: today - timedelta(days=days) for days in windows}
    current = (
        InsiderTxn.issuer_id == issuer_id,
        Filing.superseded_by_id.is_(None),
        InsiderTxn.trade_type.in_([OPEN_MARKET_BUY, OPEN_MARKET_SELL]),
        InsiderTxn.public_date >= min(starts.values()),
    )
    columns: list[Any] = [InsiderTxn.trade_type]
    for start in starts.values():
        recent = InsiderTxn.public_date >= start
        columns += [
            func.count().filter(recent),
            func.sum(InsiderTxn.value).filter(recent),
            func.count().filter(recent, InsiderTxn.is_10b5_1),
            func.max(InsiderTxn.txn_date).filter(recent),
        ]
    trades = {
        row[0]: row[1:]
        for row in session.execute(
            select(*columns)
            .join(Filing, Filing.id == InsiderTxn.filing_id)
            .where(*current)
            .group_by(InsiderTxn.trade_type)
        ).all()
    }
    people_columns: list[Any] = [InsiderTxn.trade_type]
    people_columns += [
        func.count(distinct(FilingOwner.filer_id)).filter(InsiderTxn.public_date >= start)
        for start in starts.values()
    ]
    people = {
        row[0]: row[1:]
        for row in session.execute(
            select(*people_columns)
            .join(Filing, Filing.id == InsiderTxn.filing_id)
            .join(FilingOwner, FilingOwner.filing_id == InsiderTxn.filing_id)
            .where(*current)
            .group_by(InsiderTxn.trade_type)
        ).all()
    }

    def totals(trade_type: str, index: int) -> TradeTotals:
        row = trades.get(trade_type)
        if row is None:
            return TradeTotals()
        count, value, planned, last = row[index * 4 : index * 4 + 4]
        return TradeTotals(count, value, planned, last)

    found = []
    for index, days in enumerate(starts):
        found.append(
            ActivityWindow(
                days=days,
                buys=totals(OPEN_MARKET_BUY, index),
                sells=totals(OPEN_MARKET_SELL, index),
                buyers=people.get(OPEN_MARKET_BUY, (0,) * len(starts))[index],
                sellers=people.get(OPEN_MARKET_SELL, (0,) * len(starts))[index],
            )
        )
    return found
