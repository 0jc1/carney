"""Form 144 notices of proposed sales and whether a sale followed (144-1, 144-2, UI-2, UI-6,
UI-7).

A notice row is one current notice (an amended notice reads as its latest amendment), with the
shares of the Form 4 sales matched to it and its status as of ``today``: matched, partial, open
(no sale yet, the window still open) or expired (no sale in the window).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, aliased

from carney.db.models import (
    Filer,
    Filing,
    InsiderTxn,
    Issuer,
    Notice144,
    Notice144Match,
)
from carney.sources.sec.form144.matching import match_status, matched_shares

NoticeSort = Literal["public_date", "value"]
#: unmatched: no sale yet, whether the window is open or not.
NoticeStatus = Literal["matched", "partial", "open", "expired", "unmatched"]


@dataclass
class NoticeFilter:
    filing_id: int | None = None
    issuer_id: int | None = None
    seller_filer_id: int | None = None
    status: NoticeStatus | None = None
    min_value: float | None = None
    #: Only notices filed at least this many days before ``today``.
    min_age_days: int | None = None
    since: date | None = None
    until: date | None = None


@dataclass
class NoticeRow:
    notice: Notice144
    filing: Filing
    issuer: Issuer
    seller: Filer | None
    matched: Decimal
    status: str
    sales: int
    last_sale: date | None
    #: How the seller was matched: cik, name, or None without sales.
    method: str | None


def notices_query(f: NoticeFilter, today: date) -> Select:
    n = Notice144
    matched = matched_shares()
    status = match_status(matched, today)
    m = aliased(Notice144Match, name="m")
    t = aliased(InsiderTxn, name="t")
    sales = (
        select(func.count()).where(m.notice_filing_id == n.filing_id).correlate(n).scalar_subquery()
    )
    last_sale = (
        select(func.max(t.txn_date))
        .join(m, m.txn_id == t.id)
        .where(m.notice_filing_id == n.filing_id)
        .correlate(n)
        .scalar_subquery()
    )
    method = (
        select(func.min(m.method)).where(m.notice_filing_id == n.filing_id).correlate(n)
    ).scalar_subquery()
    stmt = (
        select(
            n,
            Filing,
            Issuer,
            Filer,
            matched.label("matched"),
            status.label("status"),
            sales.label("sales"),
            last_sale.label("last_sale"),
            method.label("method"),
        )
        .join(Filing, Filing.id == n.filing_id)
        .join(Issuer, Issuer.id == n.issuer_id)
        .outerjoin(Filer, Filer.id == n.seller_filer_id)
    )
    if f.filing_id is not None:
        stmt = stmt.where(n.filing_id == f.filing_id)
    else:
        stmt = stmt.where(Filing.superseded_by_id.is_(None))
    if f.issuer_id is not None:
        stmt = stmt.where(n.issuer_id == f.issuer_id)
    if f.seller_filer_id is not None:
        stmt = stmt.where(n.seller_filer_id == f.seller_filer_id)
    if f.status == "unmatched":
        stmt = stmt.where(matched == 0)
    elif f.status is not None:
        stmt = stmt.where(status == f.status)
    if f.min_value is not None:
        stmt = stmt.where(n.value >= f.min_value)
    if f.min_age_days is not None:
        stmt = stmt.where(n.public_date <= today - timedelta(days=f.min_age_days))
    if f.since is not None:
        stmt = stmt.where(n.public_date >= f.since)
    if f.until is not None:
        stmt = stmt.where(n.public_date <= f.until)
    return stmt


def notices(
    session: Session,
    *,
    filters: NoticeFilter,
    today: date,
    sort: NoticeSort = "public_date",
    order: Literal["asc", "desc"] = "desc",
    offset: int = 0,
    limit: int = 50,
    count: bool = True,
) -> tuple[list[NoticeRow], int | None]:
    stmt = notices_query(filters, today)
    key: Any = Notice144.value if sort == "value" else Notice144.public_date
    direction = key.desc().nulls_last() if order == "desc" else key.asc().nulls_last()
    tie = Filing.accepted_at.desc().nulls_last() if order == "desc" else Filing.accepted_at.asc()
    total = (
        session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
        if count
        else None
    )
    rows = session.execute(
        stmt.order_by(direction, tie, Filing.accession.desc()).offset(offset).limit(limit)
    ).all()
    return [NoticeRow(*row) for row in rows], total


@dataclass
class MatchedSale:
    notice_filing_id: int
    txn: InsiderTxn
    filing: Filing
    method: str
    #: Shares of the sale counted against the notice.
    shares: Decimal


def matched_sales(session: Session, notice_filing_ids: list[int]) -> list[MatchedSale]:
    """The Form 4 sales matched to these notices, by sale date."""
    if not notice_filing_ids:
        return []
    rows = session.execute(
        select(
            Notice144Match.notice_filing_id,
            InsiderTxn,
            Filing,
            Notice144Match.method,
            Notice144Match.shares,
        )
        .join(InsiderTxn, InsiderTxn.id == Notice144Match.txn_id)
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .where(Notice144Match.notice_filing_id.in_(notice_filing_ids))
        .order_by(InsiderTxn.txn_date, InsiderTxn.id)
    ).all()
    return [MatchedSale(*row) for row in rows]


def issuer_notice_events(session: Session, issuer_id: int, today: date) -> list[NoticeRow]:
    """The company's current notices, for the chart (UI-2)."""
    rows, _ = notices(
        session,
        filters=NoticeFilter(issuer_id=issuer_id),
        today=today,
        order="asc",
        limit=2000,
        count=False,
    )
    return rows
