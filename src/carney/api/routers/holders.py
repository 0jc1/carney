"""5% holders from Schedules 13D and 13G (13D-3, UI-1, UI-2, UI-6, UI-7).

A stake is one filing: what its holder (the FILED BY filer) reported owning of a company then,
next to the holder's filing before it about the same company. Percentages are of the class, as
reported; the group's stake is the largest any reporting person reports, not a sum. Legacy
filings (before December 2024) are read best-effort from text: their ``confidence`` says how
sure the numbers are (NF-U3).
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from carney.api.deps import DbSession
from carney.api.schemas import FilerRef, IssuerRef, filer_sec_url
from carney.db.models import Filing
from carney.queries import entities
from carney.queries import stakes as queries

router = APIRouter(tags=["holders"])

CSV_LIMIT = 20_000
PURPOSE_EXCERPT = 400
_CIK = Annotated[str, Path(min_length=1, max_length=10, pattern=r"^\d+$")]
_ACCESSION = Annotated[str, Path(pattern=r"^\d{10}-\d{2}-\d{6}$")]


def _num(value) -> float | None:
    return None if value is None else float(value)


class Stake(BaseModel):
    accession: str
    form_type: str
    #: 13D (may seek to influence control) | 13G (passive)
    schedule: str
    amendment_no: int | None
    #: When the filing became public (its EDGAR filing date): what backtests and alerts use.
    public_date: date
    #: The event that required the filing (XML forms only).
    event_date: date | None
    issuer: IssuerRef
    #: Who filed (FILED BY); None when the filing named no filer.
    holder: FilerRef | None
    #: The first reporting person, for filings with no FILED BY.
    lead_person: str | None
    cusip: str | None
    class_title: str | None
    shares: float | None
    #: Percent of class, 0 to 100.
    percent: float | None
    #: The holder's previous filing about the company, for the change.
    prev_percent: float | None
    prev_shares: float | None
    prev_schedule: str | None
    prev_date: date | None
    #: Position in the holder's filings about the company, from 1, and how many there are.
    seq: int
    chain_length: int
    chain_key: str
    #: xml | text
    method: str
    #: high | low | none: how sure the shares and percent are.
    confidence: str
    persons: int
    #: The start of Item 4 (13D): the purpose of the transaction.
    purpose: str | None
    url: str | None

    @classmethod
    def of(cls, r: queries.StakeRow) -> Stake:
        s, f = r.stake, r.filing
        purpose = s.purpose
        if purpose and len(purpose) > PURPOSE_EXCERPT:
            purpose = purpose[:PURPOSE_EXCERPT].rsplit(" ", 1)[0] + "…"
        return cls(
            accession=f.accession,
            form_type=f.form_type,
            schedule=s.schedule,
            amendment_no=s.amendment_no,
            public_date=s.public_date,
            event_date=s.event_date,
            issuer=IssuerRef.of(r.issuer),
            holder=FilerRef.of(r.filer) if r.filer else None,
            lead_person=r.lead_person,
            cusip=s.cusip,
            class_title=s.class_title,
            shares=_num(s.shares),
            percent=_num(s.percent),
            prev_percent=_num(r.prev_percent),
            prev_shares=_num(r.prev_shares),
            prev_schedule=r.prev_schedule,
            prev_date=r.prev_date,
            seq=s.seq,
            chain_length=r.chain_length,
            chain_key=s.chain_key,
            method=s.method,
            confidence=s.confidence,
            persons=s.persons,
            purpose=purpose,
            url=f.url,
        )


class StakePage(BaseModel):
    items: list[Stake]
    total: int


class StakeQuery(BaseModel):
    """Which filings: every filter is optional, and they combine."""

    model_config = {"extra": "forbid"}

    issuer: str | None = Field(None, description="A company's CIK")
    holder: str | None = Field(None, description="A holder's (filer's) CIK")
    chain: str | None = Field(
        None, max_length=48, description="One holder's filings about one company"
    )
    schedule: Literal["13D", "13G"] | None = None
    kind: queries.StakeKind = Field(
        "all",
        description="new: a holder's first filing about a company; activist: a first 13D, or a "
        "13D after 13Gs",
    )
    latest: bool = Field(False, description="Only each holder's latest filing about a company")
    min_percent: float | None = Field(None, ge=0, le=100)
    confidence: Literal["high", "low", "none"] | None = None
    since: date | None = Field(None, description="Filed on or after (the public date)")
    until: date | None = Field(None, description="Filed on or before")


class StakeOrder(StakeQuery):
    sort: queries.StakeSort = "public_date"
    order: Literal["asc", "desc"] = "desc"


class StakePageQuery(StakeOrder):
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=200)


def _filter(db: DbSession, q: StakeQuery) -> queries.StakeFilter | None:
    """The query as a filter; None when the company or holder doesn't exist (nothing matches)."""
    issuer_id = filer_id = None
    if q.issuer is not None:
        issuer = entities.find_issuer(db, q.issuer)
        if issuer is None:
            return None
        issuer_id = issuer.id
    if q.holder is not None:
        filer = entities.find_filer(db, q.holder)
        if filer is None:
            return None
        filer_id = filer.id
    return queries.StakeFilter(
        issuer_id=issuer_id,
        filer_id=filer_id,
        chain_key=q.chain,
        schedule=q.schedule,
        kind=q.kind,
        latest=q.latest,
        min_percent=q.min_percent,
        confidence=q.confidence,
        since=q.since,
        until=q.until,
    )


@router.get("/stakes", response_model=StakePage)
def list_stakes(db: DbSession, q: Annotated[StakePageQuery, Query()]) -> StakePage:
    """13D and 13G filings: the latest first, or the largest stakes (``sort=percent``) or
    increases (``sort=change``) first."""
    f = _filter(db, q)
    if f is None:
        return StakePage(items=[], total=0)
    rows, total = queries.stakes(
        db, filters=f, sort=q.sort, order=q.order, offset=q.offset, limit=q.limit
    )
    return StakePage(items=[Stake.of(r) for r in rows], total=total or 0)


_CSV_COLUMNS = [
    "public_date",
    "form_type",
    "accession",
    "issuer_cik",
    "issuer",
    "ticker",
    "holder_cik",
    "holder",
    "cusip",
    "class",
    "shares",
    "percent",
    "prev_percent",
    "event_date",
    "confidence",
    "method",
    "url",
]


def _csv_lines(rows: list[queries.StakeRow]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_COLUMNS)
    for r in rows:
        s, f = r.stake, r.filing
        writer.writerow(
            [
                s.public_date.isoformat(),
                f.form_type,
                f.accession,
                r.issuer.cik,
                r.issuer.name,
                r.issuer.ticker or "",
                r.filer.cik if r.filer else "",
                r.filer.name if r.filer else (r.lead_person or ""),
                s.cusip or "",
                s.class_title or "",
                "" if s.shares is None else s.shares,
                "" if s.percent is None else s.percent,
                "" if r.prev_percent is None else r.prev_percent,
                s.event_date.isoformat() if s.event_date else "",
                s.confidence,
                s.method,
                f.url or "",
            ]
        )
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()


@router.get(
    "/stakes.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def stakes_csv(db: DbSession, q: Annotated[StakeOrder, Query()]) -> StreamingResponse:
    """The matching filings as CSV (at most 20,000 rows)."""
    f = _filter(db, q)
    rows = (
        []
        if f is None
        else queries.stakes(
            db, filters=f, sort=q.sort, order=q.order, limit=CSV_LIMIT, count=False
        )[0]
    )
    return StreamingResponse(
        _csv_lines(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="carney-stakes.csv"'},
    )


class StakePerson(BaseModel):
    row_no: int
    name: str | None
    cik: str | None
    sole_voting: float | None
    shared_voting: float | None
    sole_dispositive: float | None
    shared_dispositive: float | None
    shares: float | None
    percent: float | None
    #: Type of reporting person codes, e.g. "IA, HC".
    types: str | None


class StakeDetail(Stake):
    #: Item 4 in full.
    purpose_full: str | None
    rule: str | None
    reporting_persons: list[StakePerson]


@router.get("/stakes/{accession}", response_model=StakeDetail)
def stake_detail(db: DbSession, accession: _ACCESSION) -> StakeDetail:
    """One filing with every reporting person's cover page."""
    filing_id = db.scalar(
        select(Filing.id).where(Filing.source == "sec", Filing.accession == accession)
    )
    rows = (
        queries.stakes(db, filters=queries.StakeFilter(filing_id=filing_id), limit=1, count=False)[
            0
        ]
        if filing_id
        else []
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No such 13D or 13G filing")
    row = rows[0]
    return StakeDetail(
        **Stake.of(row).model_dump(),
        purpose_full=row.stake.purpose,
        rule=row.stake.rule,
        reporting_persons=[
            StakePerson(
                row_no=p.row_no,
                name=p.name,
                cik=p.cik,
                sole_voting=_num(p.sole_voting),
                shared_voting=_num(p.shared_voting),
                sole_dispositive=_num(p.sole_dispositive),
                shared_dispositive=_num(p.shared_dispositive),
                shares=_num(p.shares),
                percent=_num(p.percent),
                types=p.types,
            )
            for p in queries.persons(db, row.stake.filing_id)
        ],
    )


class HolderDetail(FilerRef):
    #: 13D and 13G filings, the companies they are about, and how many are 13Ds.
    filings: int
    companies: int
    schedule_13d: int
    first_public: date | None
    last_public: date | None
    sec_url: str


@router.get("/holders/{cik}", response_model=HolderDetail)
def holder_detail(db: DbSession, cik: _CIK) -> HolderDetail:
    """A 5% holder: their 13D and 13G filings in summary (the stakes come from ``/stakes``)."""
    filer = entities.find_filer(db, cik)
    summary = queries.holder_summary(db, filer.id) if filer else None
    if summary is None or summary.filings == 0:
        raise HTTPException(status_code=404, detail="No 13D or 13G filings by this filer")
    return HolderDetail(
        **FilerRef.of(summary.filer).model_dump(),
        filings=summary.filings,
        companies=summary.companies,
        schedule_13d=summary.activist,
        first_public=summary.first_public,
        last_public=summary.last_public,
        sec_url=filer_sec_url(summary.filer.cik),
    )
