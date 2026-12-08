"""Insider transaction feed (UI-6, UI-8, UI-9): filtered, sorted, keyset-paged, and as CSV."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from carney.api.deps import DbSession
from carney.api.schemas import FilerRef, FilingRef, IssuerRef, Owner, Role, Roles, TradeType
from carney.queries.feed import (
    FeedFilter,
    FeedOrder,
    FeedRow,
    InvalidCursorError,
    feed_page,
    iter_feed,
)
from carney.sources.sec.edgar import EASTERN

router = APIRouter(prefix="/insider", tags=["insider"])

MAX_PAGE = 500
MAX_CSV_ROWS = 100_000


class FeedFilterQuery(BaseModel):
    """Feed filters. Repeat a list parameter to give several values (``form=4&form=5``)."""

    model_config = ConfigDict(extra="forbid")

    form: list[Literal["3", "4", "5"]] = Field(
        default=[], description="Base form types; amendments are included"
    )
    trade_type: list[TradeType] = []
    role: list[Role] = Field(default=[], description="Any reporting owner has one of these roles")
    min_value: float | None = Field(default=None, ge=0, description="Minimum dollar value")
    issuer_id: int | None = None
    filer_id: int | None = None
    since: date | None = Field(default=None, description="First public date")
    until: date | None = Field(default=None, description="Last public date")
    exclude_planned: bool = Field(default=False, description="Leave out Rule 10b5-1 plan trades")
    holdings: bool = Field(default=False, description="Include holdings (no transaction)")
    derivative: bool | None = Field(
        default=None, description="true: derivative rows only; false: non-derivative only"
    )

    def to_filter(self) -> FeedFilter:
        return FeedFilter(
            forms=self.form,
            trade_types=self.trade_type,
            roles=self.role,
            min_value=Decimal(str(self.min_value)) if self.min_value is not None else None,
            issuer_id=self.issuer_id,
            filer_id=self.filer_id,
            since=self.since,
            until=self.until,
            exclude_planned=self.exclude_planned,
            holdings=self.holdings,
            derivative=self.derivative,
        )


class FeedQuery(FeedFilterQuery):
    """Feed filters and order."""

    sort: Literal["public", "txn_date", "value"] = Field(
        default="public",
        description="public: by disclosure time. Sorting by another column leaves out rows "
        "without a value for it",
    )
    order: Literal["desc", "asc"] = "desc"

    def to_order(self) -> FeedOrder:
        return FeedOrder(sort=self.sort, descending=self.order == "desc")


class Transaction(BaseModel):
    """One row of a Form 3/4/5 table: a transaction, or a holding."""

    id: int
    filing: FilingRef
    issuer: IssuerRef
    owners: list[Owner]
    public_at: datetime
    is_derivative: bool
    is_holding: bool
    security_title: str | None
    txn_date: date | None
    #: SEC transaction code (P, S, A, M, F, G, ...)
    txn_code: str | None
    trade_type: TradeType | None
    #: A (acquired) | D (disposed)
    acquired_disposed: str | None
    shares: float | None
    price: float | None
    #: shares * price, when the price is positive and plausible
    value: float | None
    shares_owned_after: float | None
    #: D (direct) | I (indirect)
    direct_indirect: str | None
    nature_of_ownership: str | None
    conversion_price: float | None
    exercise_date: date | None
    expiration_date: date | None
    underlying_title: str | None
    underlying_shares: float | None
    is_10b5_1: bool
    #: How the 10b5-1 flag was found: footnote | checkbox | remarks
    plan_basis: str | None
    #: Data-quality flags (NF-R3). A price flag (price_implausible, price_equals_shares,
    #: value_implausible) leaves the row without a value; share_math (holdings don't add up) and
    #: off_market (price far outside the day's range) are warnings.
    flags: list[str]


class TransactionPage(BaseModel):
    items: list[Transaction]
    #: Pass as ``cursor`` for the next page; null on the last page.
    next_cursor: str | None


_NESTED = {"filing", "issuer", "owners"}
_TXN_FIELDS = [name for name in Transaction.model_fields if name not in _NESTED]


def _transaction(row: FeedRow) -> Transaction:
    return Transaction(
        **{name: getattr(row.txn, name) for name in _TXN_FIELDS},
        filing=FilingRef.of(row.filing),
        issuer=IssuerRef.of(row.issuer),
        owners=[
            Owner(**FilerRef.of(filer).model_dump(), roles=Roles.of(owner))
            for owner, filer in row.owners
        ],
    )


class FeedPageQuery(FeedQuery):
    cursor: str | None = Field(default=None, description="next_cursor of the previous page")
    limit: int = Field(default=100, ge=1, le=MAX_PAGE)


class FeedCsvQuery(FeedQuery):
    max_rows: int = Field(default=10_000, ge=1, le=MAX_CSV_ROWS)


@router.get("/transactions", response_model=TransactionPage)
def transactions(db: DbSession, query: Annotated[FeedPageQuery, Query()]) -> TransactionPage:
    """Insider transactions, newest disclosed first by default; current versions only."""
    try:
        page = feed_page(
            db, query.to_filter(), query.to_order(), limit=query.limit, cursor=query.cursor
        )
    except InvalidCursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return TransactionPage(
        items=[_transaction(row) for row in page.rows], next_cursor=page.next_cursor
    )


CSV_COLUMNS = (
    "public_date",
    "accepted_at",
    "form_type",
    "accession",
    "filing_url",
    "issuer_cik",
    "issuer_name",
    "ticker",
    "owner_ciks",
    "owner_names",
    "owner_roles",
    "security_title",
    "derivative",
    "holding",
    "txn_date",
    "txn_code",
    "trade_type",
    "acquired_disposed",
    "shares",
    "price",
    "value",
    "shares_owned_after",
    "direct_indirect",
    "nature_of_ownership",
    "is_10b5_1",
    "plan_basis",
    "flags",
)


def _text(value: str | None) -> str:
    """Neutralize text a spreadsheet would run as a formula (CSV injection)."""
    if value and value[0] in "=+-@\t\r":
        return "'" + value
    return value or ""


def _number(value: Decimal | None) -> str:
    return "" if value is None else format(value, "f")


def csv_record(row: FeedRow) -> list[Any]:
    t, f, i = row.txn, row.filing, row.issuer
    return [
        f.public_date.isoformat(),
        f.accepted_at.isoformat() if f.accepted_at else "",
        f.form_type,
        f.accession,
        f.url or "",
        i.cik,
        _text(i.name),
        i.ticker or "",
        "; ".join(filer.cik for _, filer in row.owners),
        _text("; ".join(filer.name for _, filer in row.owners)),
        _text("; ".join(Roles.of(owner).describe() for owner, _ in row.owners)),
        _text(t.security_title),
        "yes" if t.is_derivative else "no",
        "yes" if t.is_holding else "no",
        t.txn_date.isoformat() if t.txn_date else "",
        t.txn_code or "",
        t.trade_type or "",
        t.acquired_disposed or "",
        _number(t.shares),
        _number(t.price),
        _number(t.value),
        _number(t.shares_owned_after),
        t.direct_indirect or "",
        _text(t.nature_of_ownership),
        "yes" if t.is_10b5_1 else "no",
        t.plan_basis or "",
        " ".join(t.flags),
    ]


@router.get(
    "/transactions.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def transactions_csv(
    request: Request, query: Annotated[FeedCsvQuery, Query()]
) -> StreamingResponse:
    """The feed as CSV (UI-8), with full-precision numbers, up to ``max_rows`` rows."""
    flt, order, max_rows = query.to_filter(), query.to_order(), query.max_rows

    def generate() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(CSV_COLUMNS)
        with request.app.state.session_factory() as session:
            for n, row in enumerate(iter_feed(session, flt, order, max_rows=max_rows), 1):
                writer.writerow(csv_record(row))
                if n % 500 == 0:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate()
        yield buffer.getvalue()

    stamp = datetime.now(EASTERN).strftime("%Y%m%d-%H%M")
    return StreamingResponse(
        generate(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="carney-insider-transactions-{stamp}.csv"'
        },
    )
