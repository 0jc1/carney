"""Form 144 notices of proposed sales and the Form 4 sales that followed (144-1, 144-2, UI-2,
UI-6, UI-7).

A notice says an affiliate means to sell restricted or control securities within about three
months. Whether they did shows on their Form 4s: the sales matched to the notice (by the
seller's CIK, else by name within the company) and the notice's status as of today.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from carney.api.deps import DbSession
from carney.api.schemas import FilerRef, IssuerRef
from carney.db.models import Filing
from carney.queries import entities
from carney.queries import notices as queries
from carney.sources.sec.edgar import EASTERN

router = APIRouter(tags=["form144"])

CSV_LIMIT = 20_000
_ACCESSION = Annotated[str, Path(pattern=r"^\d{10}-\d{2}-\d{6}$")]


def _today() -> date:
    return datetime.now(EASTERN).date()


def _num(value) -> float | None:
    return None if value is None else float(value)


class Form144Notice(BaseModel):
    accession: str
    form_type: str
    #: When the notice became public (its EDGAR filing date).
    public_date: date
    issuer: IssuerRef
    #: The seller as a filer, when the notice gives their CIK.
    seller: FilerRef | None
    #: The seller's name as written on the notice.
    seller_name: str | None
    #: As filed: Director, Officer, 10% Securityholder...
    relationships: list[str]
    class_title: str | None
    #: Shares to be sold and their aggregate market value, as filed.
    shares: float | None
    value: float | None
    approx_sale_date: date | None
    broker: str | None
    exchange: str | None
    #: When a Rule 10b5-1 plan for the sale was adopted, if the notice says.
    plan_adoption_date: date | None
    #: Sales from this day to ``window_end`` count against the notice.
    window_start: date
    window_end: date
    #: matched | partial | open (no sale yet, the window still open) | expired
    status: Literal["matched", "partial", "open", "expired"]
    #: Shares of matched Form 4 sales, how many sales, and the latest sale date.
    matched_shares: float
    sales: int
    last_sale: date | None
    #: cik | name (a lower-confidence match by name within the company)
    match_method: str | None
    url: str | None

    @classmethod
    def of(cls, r: queries.NoticeRow) -> Form144Notice:
        n, f = r.notice, r.filing
        return cls(
            accession=f.accession,
            form_type=f.form_type,
            public_date=n.public_date,
            issuer=IssuerRef.of(r.issuer),
            seller=FilerRef.of(r.seller) if r.seller else None,
            seller_name=n.seller_name,
            relationships=list(n.relationships or []),
            class_title=n.class_title,
            shares=_num(n.shares),
            value=_num(n.value),
            approx_sale_date=n.approx_sale_date,
            broker=n.broker,
            exchange=n.exchange,
            plan_adoption_date=n.plan_adoption_date,
            window_start=n.window_start,
            window_end=n.window_end,
            status=r.status,  # type: ignore[arg-type]
            matched_shares=float(r.matched or 0),
            sales=r.sales,
            last_sale=r.last_sale,
            match_method=r.method,
            url=f.url,
        )


class NoticePage(BaseModel):
    items: list[Form144Notice]
    total: int


class NoticeQuery(BaseModel):
    """Which notices: every filter is optional, and they combine."""

    model_config = {"extra": "forbid"}

    issuer: str | None = Field(None, description="A company's CIK")
    seller: str | None = Field(None, description="The seller's CIK")
    status: queries.NoticeStatus | None = Field(
        None,
        description="matched, partial, open (no sale yet, window open), expired (no sale in the "
        "window) or unmatched (open or expired)",
    )
    min_value: float | None = Field(None, ge=0, description="Aggregate market value, in dollars")
    min_age_days: int | None = Field(
        None, ge=0, le=365, description="Filed at least this many days ago"
    )
    since: date | None = Field(None, description="Filed on or after (the public date)")
    until: date | None = Field(None, description="Filed on or before")


class NoticeOrder(NoticeQuery):
    sort: queries.NoticeSort = "public_date"
    order: Literal["asc", "desc"] = "desc"


class NoticePageQuery(NoticeOrder):
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=200)


def _filter(db: DbSession, q: NoticeQuery) -> queries.NoticeFilter | None:
    issuer_id = seller_id = None
    if q.issuer is not None:
        issuer = entities.find_issuer(db, q.issuer)
        if issuer is None:
            return None
        issuer_id = issuer.id
    if q.seller is not None:
        filer = entities.find_filer(db, q.seller)
        if filer is None:
            return None
        seller_id = filer.id
    return queries.NoticeFilter(
        issuer_id=issuer_id,
        seller_filer_id=seller_id,
        status=q.status,
        min_value=q.min_value,
        min_age_days=q.min_age_days,
        since=q.since,
        until=q.until,
    )


@router.get("/notices", response_model=NoticePage)
def list_notices(db: DbSession, q: Annotated[NoticePageQuery, Query()]) -> NoticePage:
    """Current Form 144 notices (amended ones as their latest amendment), the latest first or
    the largest (``sort=value``) first."""
    f = _filter(db, q)
    if f is None:
        return NoticePage(items=[], total=0)
    rows, total = queries.notices(
        db,
        filters=f,
        today=_today(),
        sort=q.sort,
        order=q.order,
        offset=q.offset,
        limit=q.limit,
    )
    return NoticePage(items=[Form144Notice.of(r) for r in rows], total=total or 0)


_CSV_COLUMNS = [
    "public_date",
    "form_type",
    "accession",
    "issuer_cik",
    "issuer",
    "ticker",
    "seller_cik",
    "seller",
    "relationships",
    "shares",
    "value",
    "approx_sale_date",
    "broker",
    "status",
    "matched_shares",
    "sales",
    "last_sale",
    "url",
]


def _csv_lines(rows: list[queries.NoticeRow]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_COLUMNS)
    for r in rows:
        n, f = r.notice, r.filing
        writer.writerow(
            [
                n.public_date.isoformat(),
                f.form_type,
                f.accession,
                r.issuer.cik,
                r.issuer.name,
                r.issuer.ticker or "",
                r.seller.cik if r.seller else "",
                n.seller_name or "",
                "; ".join(n.relationships or []),
                "" if n.shares is None else n.shares,
                "" if n.value is None else n.value,
                n.approx_sale_date.isoformat() if n.approx_sale_date else "",
                n.broker or "",
                r.status,
                r.matched,
                r.sales,
                r.last_sale.isoformat() if r.last_sale else "",
                f.url or "",
            ]
        )
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()


@router.get(
    "/notices.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def notices_csv(db: DbSession, q: Annotated[NoticeOrder, Query()]) -> StreamingResponse:
    """The matching notices as CSV (at most 20,000 rows)."""
    f = _filter(db, q)
    rows = (
        []
        if f is None
        else queries.notices(
            db,
            filters=f,
            today=_today(),
            sort=q.sort,
            order=q.order,
            limit=CSV_LIMIT,
            count=False,
        )[0]
    )
    return StreamingResponse(
        _csv_lines(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="carney-form144.csv"'},
    )


class NoticeLine(BaseModel):
    """One class of securities to be sold (Table 1)."""

    class_title: str | None
    broker: str | None
    shares: float | None
    value: float | None
    outstanding: float | None
    approx_sale_date: date | None
    exchange: str | None


class MatchedSale(BaseModel):
    """A Form 4 sale counted against the notice."""

    accession: str
    txn_date: date | None
    public_date: date
    shares: float | None
    #: Shares counted against this notice (a sale larger than what the notice had left counts
    #: only in part).
    counted: float
    price: float | None
    is_10b5_1: bool
    method: str
    url: str | None


class Form144NoticeDetail(Form144Notice):
    lines: list[NoticeLine]
    #: Securities sold by the seller in the three months before the notice, as filed.
    sold_past_3_months: list[dict]
    notice_date: date | None
    matched_sales: list[MatchedSale]


def _line(raw: dict) -> NoticeLine:
    def num(key: str) -> float | None:
        value = raw.get(key)
        return None if value in (None, "") else float(value)

    sale = raw.get("date")
    return NoticeLine(
        class_title=raw.get("class"),
        broker=raw.get("broker"),
        shares=num("shares"),
        value=num("value"),
        outstanding=num("outstanding"),
        approx_sale_date=date.fromisoformat(sale) if sale else None,
        exchange=raw.get("exchange"),
    )


@router.get("/notices/{accession}", response_model=Form144NoticeDetail)
def notice_detail(db: DbSession, accession: _ACCESSION) -> Form144NoticeDetail:
    """One notice with every line and the Form 4 sales matched to it."""
    filing_id = db.scalar(
        select(Filing.id).where(Filing.source == "sec", Filing.accession == accession)
    )
    rows = (
        queries.notices(
            db,
            filters=queries.NoticeFilter(filing_id=filing_id),
            today=_today(),
            limit=1,
            count=False,
        )[0]
        if filing_id
        else []
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No such Form 144 notice")
    row = rows[0]
    sales = queries.matched_sales(db, [row.notice.filing_id])
    return Form144NoticeDetail(
        **Form144Notice.of(row).model_dump(),
        lines=[_line(raw) for raw in row.notice.lines or []],
        sold_past_3_months=list(row.notice.sold_past_3_months or []),
        notice_date=row.notice.notice_date,
        matched_sales=[
            MatchedSale(
                accession=s.filing.accession,
                txn_date=s.txn.txn_date,
                public_date=s.filing.public_date,
                shares=_num(s.txn.shares),
                counted=float(s.shares),
                price=_num(s.txn.price),
                is_10b5_1=s.txn.is_10b5_1,
                method=s.method,
                url=s.filing.url,
            )
            for s in sales
        ],
    )
