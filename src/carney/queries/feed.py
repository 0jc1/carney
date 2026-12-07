"""The insider transaction feed (UI-6, UI-8, UI-9): filters, sorting and keyset pages.

Only current versions are listed: rows of a filing superseded by an amendment are left out
(ING-8). Pages are keyset-paginated on (sort key, id), so deep pages cost the same as the first.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import Select, exists, or_, select, tuple_
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, FilingOwner, InsiderTxn, Issuer
from carney.sources.sec.edgar import EASTERN

Role = Literal["director", "officer", "ten_percent_owner", "other"]
Sort = Literal["public", "txn_date", "value"]
ROLES: tuple[Role, ...] = ("director", "officer", "ten_percent_owner", "other")
_ROLE_COLUMNS = {
    "director": FilingOwner.is_director,
    "officer": FilingOwner.is_officer,
    "ten_percent_owner": FilingOwner.is_ten_percent_owner,
    "other": FilingOwner.is_other,
}
_SORT_COLUMNS: dict[str, Any] = {
    "public": InsiderTxn.public_at,
    "txn_date": InsiderTxn.txn_date,
    "value": InsiderTxn.value,
}
#: How long before its public date a filing can have been accepted: EDGAR dates a filing
#: accepted after 5:30 pm on the next business day, which can be after a long weekend.
_MAX_DATING_LAG = timedelta(days=7)


class InvalidCursorError(ValueError):
    pass


@dataclass(frozen=True)
class FeedFilter:
    #: Base form types ("3", "4", "5"); their amendments are included.
    forms: Sequence[str] = ()
    trade_types: Sequence[str] = ()
    #: Any reporting owner on the filing has one of these roles.
    roles: Sequence[str] = ()
    min_value: Decimal | None = None
    issuer_id: int | None = None
    filer_id: int | None = None
    #: Public date range, inclusive.
    since: date | None = None
    until: date | None = None
    #: Leave out trades made under a Rule 10b5-1 plan.
    exclude_planned: bool = False
    #: Include holdings (positions reported without a transaction).
    holdings: bool = False
    #: True: derivative rows only; False: non-derivative only; None: both.
    derivative: bool | None = None


@dataclass(frozen=True)
class FeedOrder:
    """``public`` is newest-disclosed first. Sorting by another column leaves out rows
    without a value for it (holdings have no transaction date; many rows have no dollar value)."""

    sort: Sort = "public"
    descending: bool = True


@dataclass
class FeedRow:
    txn: InsiderTxn
    filing: Filing
    issuer: Issuer
    owners: list[tuple[FilingOwner, Filer]] = field(default_factory=list)


@dataclass
class FeedPage:
    rows: list[FeedRow]
    next_cursor: str | None


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=EASTERN)


def filtered(flt: FeedFilter) -> Select[Any]:
    """Transactions matching ``flt``, with their filing and issuer, current versions only."""
    stmt = (
        select(InsiderTxn, Filing, Issuer)
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .join(Issuer, Issuer.id == InsiderTxn.issuer_id)
        .where(Filing.superseded_by_id.is_(None))
    )
    if flt.forms:
        forms = [form for base in flt.forms for form in (base, f"{base}/A")]
        stmt = stmt.where(Filing.form_type.in_(forms))
    if flt.trade_types:
        stmt = stmt.where(InsiderTxn.trade_type.in_(list(flt.trade_types)))
    if not flt.holdings:
        stmt = stmt.where(InsiderTxn.is_holding.is_(False))
    if flt.derivative is not None:
        stmt = stmt.where(InsiderTxn.is_derivative.is_(flt.derivative))
    if flt.min_value is not None:
        stmt = stmt.where(InsiderTxn.value >= flt.min_value)
    if flt.exclude_planned:
        stmt = stmt.where(InsiderTxn.is_10b5_1.is_(False))
    if flt.issuer_id is not None:
        stmt = stmt.where(InsiderTxn.issuer_id == flt.issuer_id)
    if flt.filer_id is not None:
        stmt = stmt.where(
            InsiderTxn.filing_id.in_(
                select(FilingOwner.filing_id).where(FilingOwner.filer_id == flt.filer_id)
            )
        )
    if flt.roles:
        unknown = set(flt.roles) - set(ROLES)
        if unknown:
            raise ValueError(f"unknown roles: {sorted(unknown)}")
        stmt = stmt.where(
            exists().where(
                FilingOwner.filing_id == InsiderTxn.filing_id,
                or_(*(_ROLE_COLUMNS[role] for role in flt.roles)),
            )
        )
    # The public_at bounds are implied by the public dates; they let the sort index skip ahead.
    if flt.since is not None:
        stmt = stmt.where(
            InsiderTxn.public_date >= flt.since,
            InsiderTxn.public_at >= _start_of(flt.since - _MAX_DATING_LAG),
        )
    if flt.until is not None:
        stmt = stmt.where(
            InsiderTxn.public_date <= flt.until,
            InsiderTxn.public_at < _start_of(flt.until + timedelta(days=1)),
        )
    return stmt


def encode_cursor(order: FeedOrder, row: FeedRow) -> str:
    key = getattr(row.txn, _SORT_COLUMNS[order.sort].key)
    payload = json.dumps(
        [order.sort, str(key) if isinstance(key, Decimal) else key.isoformat(), row.txn.id]
    )
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(order: FeedOrder, cursor: str) -> tuple[Any, int]:
    try:
        sort, key, txn_id = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if sort != order.sort or not isinstance(txn_id, int) or not isinstance(key, str):
            raise InvalidCursorError("cursor is for another sort order")
        if sort == "public":
            value: Any = datetime.fromisoformat(key)
        elif sort == "txn_date":
            value = date.fromisoformat(key)
        else:
            value = Decimal(key)
    except (ValueError, TypeError, InvalidOperation, binascii.Error) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    return value, txn_id


def _ordered(stmt: Select[Any], order: FeedOrder, cursor: str | None) -> Select[Any]:
    key = _SORT_COLUMNS[order.sort]
    if order.sort != "public":
        stmt = stmt.where(key.is_not(None))
    if cursor:
        value, txn_id = decode_cursor(order, cursor)
        position = tuple_(key, InsiderTxn.id)
        bound = tuple_(value, txn_id)
        stmt = stmt.where(position < bound if order.descending else position > bound)
    if order.descending:
        return stmt.order_by(key.desc(), InsiderTxn.id.desc())
    return stmt.order_by(key.asc(), InsiderTxn.id.asc())


def attach_owners(session: Session, rows: list[FeedRow]) -> None:
    """Load the reporting owners of each row's filing (one query per page)."""
    filing_ids = {row.filing.id for row in rows}
    if not filing_ids:
        return
    owners: dict[int, list[tuple[FilingOwner, Filer]]] = defaultdict(list)
    result = session.execute(
        select(FilingOwner, Filer)
        .join(Filer, Filer.id == FilingOwner.filer_id)
        .where(FilingOwner.filing_id.in_(filing_ids))
        .order_by(FilingOwner.filing_id, Filer.name, Filer.id)
    )
    for owner, filer in result:
        owners[owner.filing_id].append((owner, filer))
    for row in rows:
        row.owners = owners.get(row.filing.id, [])


def feed_page(
    session: Session,
    flt: FeedFilter,
    order: FeedOrder | None = None,
    *,
    limit: int = 100,
    cursor: str | None = None,
) -> FeedPage:
    order = order or FeedOrder()
    stmt = _ordered(filtered(flt), order, cursor).limit(limit + 1)
    rows = [FeedRow(txn, filing, issuer) for txn, filing, issuer in session.execute(stmt).all()]
    more = len(rows) > limit
    rows = rows[:limit]
    attach_owners(session, rows)
    return FeedPage(rows, encode_cursor(order, rows[-1]) if more and rows else None)


def iter_feed(
    session: Session,
    flt: FeedFilter,
    order: FeedOrder | None = None,
    *,
    max_rows: int,
    batch: int = 2000,
) -> Iterator[FeedRow]:
    """All matching rows (up to ``max_rows``), fetched a page at a time (CSV export)."""
    order = order or FeedOrder()
    cursor: str | None = None
    sent = 0
    while sent < max_rows:
        page = feed_page(session, flt, order, limit=min(batch, max_rows - sent), cursor=cursor)
        yield from page.rows
        sent += len(page.rows)
        session.expunge_all()
        if page.next_cursor is None:
            return
        cursor = page.next_cursor
