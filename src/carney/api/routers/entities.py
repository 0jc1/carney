"""Search (UI-1), the company page with its institutional ownership (UI-2) and the insider page
(UI-3). Entities are addressed by CIK, which stays stable across rebuilds of the database
(ID-3)."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from carney.api.deps import DbSession
from carney.api.routers.funds import ChangeQuery, parse_changes
from carney.api.schemas import (
    FilerRef,
    IssuerRef,
    PoliticianRef,
    Roles,
    filer_sec_url,
    issuer_sec_url,
)
from carney.db.models import Issuer
from carney.queries import consensus, entities, funds, ownership, search
from carney.queries.ownership import HolderSort
from carney.sources.identifiers.mapping import latest_complete_quarter
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.model import quarter_end

router = APIRouter(tags=["entities"])


class IssuerHit(IssuerRef):
    #: cik | ticker | former_ticker | name
    match: str
    sic_description: str | None
    last_public_date: date | None


class FilerHit(FilerRef):
    match: str
    last_public_date: date | None
    #: The company in their latest filing, and their roles there.
    latest_issuer: IssuerRef | None
    latest_roles: Roles | None


class ManagerHit(FilerRef):
    match: str
    #: Its latest summarized quarter (period of report), long value and positions.
    quarter: date | None
    long_value: float | None
    positions: int | None


class HolderHit(FilerRef):
    match: str
    #: Companies they filed a 13D or 13G about, and the latest such filing's date.
    companies: int
    last_public_date: date | None


class MemberHit(PoliticianRef):
    #: Serving now.
    current: bool
    #: Trade reports filed, and the latest one's filing date.
    reports: int
    last_filed: date | None


class SearchResults(BaseModel):
    query: str
    issuers: list[IssuerHit]
    filers: list[FilerHit]
    #: 13F managers (funds).
    managers: list[ManagerHit]
    #: 5% holders (filers of Schedules 13D and 13G).
    holders: list[HolderHit]
    #: Members of Congress.
    members: list[MemberHit]


@router.get("/search", response_model=SearchResults)
def search_entities(
    db: DbSession,
    q: Annotated[
        str,
        Query(min_length=1, max_length=100, description="Name, ticker, CIK or Bioguide ID"),
    ],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SearchResults:
    """Companies, insiders, 13F managers, 5% holders and members of Congress by name (every word,
    any order), ticker, CIK, Bioguide ID or House seat ("MO-4")."""
    issuers = [
        IssuerHit(
            **IssuerRef.of(hit.issuer).model_dump(),
            match=hit.match,
            sic_description=hit.issuer.sic_description,
            last_public_date=hit.last_public_date,
        )
        for hit in search.search_issuers(db, q, limit=limit)
    ]
    filers = [
        FilerHit(
            **FilerRef.of(hit.filer).model_dump(),
            match=hit.match,
            last_public_date=hit.last_public_date,
            latest_issuer=IssuerRef.of(hit.latest_issuer) if hit.latest_issuer else None,
            latest_roles=Roles.of(hit.latest_owner) if hit.latest_owner else None,
        )
        for hit in search.search_filers(db, q, limit=limit)
    ]
    managers = [
        ManagerHit(
            **FilerRef.of(hit.filer).model_dump(),
            match=hit.match,
            quarter=hit.latest.quarter if hit.latest else None,
            long_value=hit.latest.long_value if hit.latest else None,
            positions=hit.latest.positions if hit.latest else None,
        )
        for hit in search.search_managers(db, q, limit=limit)
    ]
    holders = [
        HolderHit(
            **FilerRef.of(hit.filer).model_dump(),
            match=hit.match,
            companies=hit.companies,
            last_public_date=hit.last_public_date,
        )
        for hit in search.search_holders(db, q, limit=limit)
    ]
    members = [
        MemberHit(
            **PoliticianRef.of(hit.politician).model_dump(),
            current=hit.politician.current,
            reports=hit.reports,
            last_filed=hit.last_filed,
        )
        for hit in search.search_politicians(db, q, limit=limit)
    ]
    return SearchResults(
        query=q,
        issuers=issuers,
        filers=filers,
        managers=managers,
        holders=holders,
        members=members,
    )


class TradeTotals(BaseModel):
    trades: int
    value: float | None
    #: Of which under a Rule 10b5-1 plan.
    planned: int
    last_date: date | None


class Relationship(BaseModel):
    """A filer reporting on a company: roles as of the latest filing, and their history."""

    issuer: IssuerRef
    filer: FilerRef
    roles: Roles
    filings: int
    first_public_date: date
    last_public_date: date
    #: Open-market purchases and sales over all loaded history.
    buys: TradeTotals
    sells: TradeTotals


class ActivityWindow(BaseModel):
    days: int
    buys: TradeTotals
    sells: TradeTotals
    #: Distinct insiders who bought / sold.
    buyers: int
    sellers: int


class TickerSpan(BaseModel):
    ticker: str
    #: form345 (as reported) | company_tickers (SEC mapping) | manual
    source: str
    first_seen: date
    last_seen: date


class IssuerDetail(IssuerRef):
    sic: str | None
    sic_description: str | None
    sec_url: str
    tickers: list[TickerSpan]
    latest_public_date: date | None
    #: Open-market buying and selling in the last 90 and 365 days, by public date.
    activity: list[ActivityWindow]
    insiders: list[Relationship]


class FilerDetail(FilerRef):
    sec_url: str
    latest_public_date: date | None
    companies: list[Relationship]
    #: Files Forms 3, 4, 5 (otherwise the insider page has nothing to show).
    has_insider_filings: bool
    #: Files 13F reports: it has a fund page.
    is_manager: bool


def _totals(totals: entities.TradeTotals) -> TradeTotals:
    return TradeTotals(
        trades=totals.trades,
        value=totals.value,  # Decimal → float
        planned=totals.planned,
        last_date=totals.last_date,
    )


def _relationship(rel: entities.Relationship) -> Relationship:
    return Relationship(
        issuer=IssuerRef.of(rel.issuer),
        filer=FilerRef.of(rel.filer),
        roles=Roles.of(rel.roles),
        filings=rel.filings,
        first_public_date=rel.first_public_date,
        last_public_date=rel.last_public_date,
        buys=_totals(rel.buys),
        sells=_totals(rel.sells),
    )


@router.get("/issuers/{cik}", response_model=IssuerDetail)
def issuer_detail(db: DbSession, cik: str) -> IssuerDetail:
    """A company: tickers, insiders and their recent open-market activity."""
    issuer = entities.find_issuer(db, cik)
    if issuer is None:
        raise HTTPException(status_code=404, detail="No company with this CIK")
    today = datetime.now(EASTERN).date()
    return IssuerDetail(
        **IssuerRef.of(issuer).model_dump(),
        sic=issuer.sic,
        sic_description=issuer.sic_description,
        sec_url=issuer_sec_url(issuer.cik),
        tickers=[
            TickerSpan(
                ticker=t.ticker, source=t.source, first_seen=t.first_seen, last_seen=t.last_seen
            )
            for t in entities.issuer_tickers(db, issuer.id)
        ],
        latest_public_date=entities.latest_public_date(db, issuer_id=issuer.id),
        activity=[
            ActivityWindow(
                days=window.days,
                buys=_totals(window.buys),
                sells=_totals(window.sells),
                buyers=window.buyers,
                sellers=window.sellers,
            )
            for window in entities.issuer_activity(db, issuer.id, today=today)
        ],
        insiders=[_relationship(r) for r in entities.relationships(db, issuer_id=issuer.id)],
    )


@router.get("/filers/{cik}", response_model=FilerDetail)
def filer_detail(db: DbSession, cik: str) -> FilerDetail:
    """An insider: the companies they report on, with their roles and open-market trading."""
    filer = entities.find_filer(db, cik)
    if filer is None:
        raise HTTPException(status_code=404, detail="No insider with this CIK")
    return FilerDetail(
        **FilerRef.of(filer).model_dump(),
        sec_url=filer_sec_url(filer.cik),
        latest_public_date=entities.latest_public_date(db, filer_id=filer.id),
        companies=[_relationship(r) for r in entities.relationships(db, filer_id=filer.id)],
        has_insider_filings=funds.has_insider_filings(db, filer.id),
        is_manager=funds.is_manager(db, filer.id),
    )


# --- institutional ownership (13F) ---------------------------------------------------------------


def _issuer(db: DbSession, cik: str) -> Issuer:
    issuer = entities.find_issuer(db, cik)
    if issuer is None:
        raise HTTPException(status_code=404, detail="No company with this CIK")
    return issuer


Kind13F = Annotated[str, Query(pattern="^(SH|PRN|CALL|PUT)$", description="SH | PRN | CALL | PUT")]


class OwnershipQuarter(BaseModel):
    """One of the company's securities in one quarter's 13F reports. Holders are managers; the
    previous-quarter numbers count managers that reported both quarters; ``bought`` and ``sold``
    are dollars at each manager's implied price."""

    quarter: date
    #: ``T:<ticker>`` for CUSIPs linked to a priced security, else ``C:<cusip>``.
    position_key: str
    kind: str
    cusip: str | None
    ticker: str | None
    name: str | None
    holders: int
    prev_holders: int
    new_holders: int
    added: int
    reduced: int
    unchanged: int
    sold_out: int
    first_report: int
    shares: float
    #: Adjusted for splits by ``split_factor``.
    prev_shares: float
    value: float
    prev_value: float
    bought: float
    sold: float
    split_factor: float
    flags: list[str]


class IssuerOwnership(BaseModel):
    #: Oldest first, every security of the company.
    quarters: list[OwnershipQuarter]
    #: The latest quarter whose reports are in; later ones are still being filed.
    latest_complete: date | None
    #: Managers that reported for each quarter shown.
    managers: dict[date, int]


@router.get("/issuers/{cik}/ownership", response_model=IssuerOwnership)
def issuer_ownership(db: DbSession, cik: str, kind: Kind13F = "SH") -> IssuerOwnership:
    """The company's institutional holders by quarter, from 13F reports."""
    issuer = _issuer(db, cik)
    rows = ownership.history(db, issuer.id, kind)
    quarters = {row.quarter for row in rows}
    return IssuerOwnership(
        quarters=[OwnershipQuarter.model_validate(row, from_attributes=True) for row in rows],
        latest_complete=latest_complete_quarter(db, datetime.now(EASTERN).date()),
        managers={q: n for q, n in consensus.manager_counts(db).items() if q in quarters},
    )


class Holder(BaseModel):
    """A manager's position in the security that quarter, with its change from the quarter
    before (13F-5). ``weight`` is its share of the manager's long value."""

    manager: FilerRef
    cusip: str | None
    shares: float
    value: float
    weight: float | None
    #: Adjusted for splits by ``split_factor``.
    prev_shares: float
    prev_value: float
    #: new | added | reduced | unchanged | sold_out | first_report
    change: str
    change_shares: float | None
    change_pct: float | None
    split_factor: float

    @classmethod
    def of(cls, h: ownership.Holder) -> Holder:
        return cls(
            manager=FilerRef(
                id=h.manager_id, cik=h.manager_cik, name=h.manager_name, kind=h.manager_kind
            ),
            cusip=h.cusip,
            shares=h.shares,
            value=h.value,
            weight=h.weight,
            prev_shares=h.prev_shares,
            prev_value=h.prev_value,
            change=h.change,
            change_shares=h.change_shares,
            change_pct=h.change_pct,
            split_factor=h.split_factor,
        )


class HoldersPage(BaseModel):
    quarter: date
    previous: date
    position_key: str
    kind: str
    total: int
    items: list[Holder]


KeyQuery = Annotated[
    str,
    Query(min_length=3, max_length=200, description="A position_key from the ownership history"),
]


def _holders(
    db: DbSession,
    cik: str,
    key: str,
    kind: str,
    quarter: date,
    *,
    change: list[str] | None,
    q: str | None,
    sort: HolderSort,
    order: str,
    offset: int = 0,
    limit: int,
    paged: bool = True,
) -> tuple[date, list[ownership.Holder], int]:
    issuer = _issuer(db, cik)
    chosen = quarter_end(quarter)
    cusips = ownership.cusips_of(db, issuer.id)
    if key.startswith("C:") and key[2:] not in cusips:
        raise HTTPException(status_code=404, detail="Not a security of this company")
    items, total = ownership.holders(
        db,
        cusips,
        key,
        kind,
        chosen,
        changes=parse_changes(change),
        q=q,
        sort=sort,
        descending=order == "desc",
        offset=offset,
        limit=limit,
        paged=paged,
    )
    return chosen, items, total


QuarterParam = Annotated[date, Query(description="Any day of the quarter")]
OrderQuery = Annotated[str, Query(pattern="^(asc|desc)$")]


@router.get("/issuers/{cik}/holders", response_model=HoldersPage)
def issuer_holders(
    db: DbSession,
    cik: str,
    key: KeyQuery,
    quarter: QuarterParam,
    kind: Kind13F = "SH",
    change: ChangeQuery = None,
    q: Annotated[str | None, Query(max_length=100, description="Manager name")] = None,
    sort: HolderSort = HolderSort.value,
    order: OrderQuery = "desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> HoldersPage:
    """The managers holding one of the company's securities in a quarter (and those that sold
    out of it since the last), with their changes; paged and sorted on the server."""
    chosen, items, total = _holders(
        db,
        cik,
        key,
        kind,
        quarter,
        change=change,
        q=q,
        sort=sort,
        order=order,
        offset=offset,
        limit=limit,
    )
    return HoldersPage(
        quarter=chosen,
        previous=derive.previous_quarter(chosen),
        position_key=key,
        kind=kind,
        total=total,
        items=[Holder.of(h) for h in items],
    )


_HOLDER_CSV = [
    "quarter",
    "manager_cik",
    "manager_name",
    "cusip",
    "kind",
    "shares",
    "value_usd",
    "weight",
    "change",
    "prev_shares_split_adjusted",
    "prev_value_usd",
    "change_shares",
    "change_pct",
    "split_factor",
]


@router.get(
    "/issuers/{cik}/holders.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def issuer_holders_csv(
    db: DbSession,
    cik: str,
    key: KeyQuery,
    quarter: QuarterParam,
    kind: Kind13F = "SH",
    change: ChangeQuery = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: HolderSort = HolderSort.value,
    order: OrderQuery = "desc",
) -> StreamingResponse:
    """Every matching holder of the quarter (up to 100,000) as CSV."""
    chosen, items, _ = _holders(
        db,
        cik,
        key,
        kind,
        quarter,
        change=change,
        q=q,
        sort=sort,
        order=order,
        limit=ownership.CSV_LIMIT,
        paged=False,
    )

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_HOLDER_CSV)
        for h in items:
            writer.writerow(
                [
                    chosen.isoformat(),
                    h.manager_cik,
                    h.manager_name,
                    h.cusip,
                    kind,
                    h.shares,
                    round(h.value, 2),
                    h.weight,
                    h.change,
                    h.prev_shares,
                    round(h.prev_value, 2),
                    h.change_shares,
                    h.change_pct,
                    h.split_factor,
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    slug = key.replace(":", "-").replace("/", "-")
    name = f"carney-holders-{slug}-{kind}-{chosen.isoformat()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
