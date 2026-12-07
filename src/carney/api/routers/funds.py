"""The fund page (UI-4): a 13F manager's quarters, holdings with their changes, position
histories and sectors. Managers are addressed by CIK (ID-3)."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from carney.api.deps import DbSession
from carney.api.schemas import FilerRef
from carney.db.models import Filer, ManagerQuarter13F
from carney.queries import funds
from carney.queries.funds import HoldingSort, Kind
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.model import quarter_end

router = APIRouter(tags=["funds"])


def manager_sec_url(cik: str) -> str:
    return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=13F"


class OtherManager(BaseModel):
    """Another manager named on a cover or summary page."""

    cik: str | None = None
    name: str | None = None
    file_number: str | None = None

    @classmethod
    def of(cls, ref: dict[str, Any]) -> OtherManager:
        return cls(cik=ref.get("cik"), name=ref.get("name"), file_number=ref.get("file_number"))


class FundQuarter(BaseModel):
    """One quarter of the manager's reports, summarized (values in dollars, corrected for
    units). ``quarter`` is the period of report; the public dates are when the filings were."""

    quarter: date
    first_public: date
    last_public: date
    reported_value: float
    long_value: float
    positions: int
    options: int
    top10_weight: float | None
    has_previous: bool
    prev_long_value: float | None
    bought: float | None
    sold: float | None
    turnover: float | None
    new_positions: int
    added: int
    reduced: int
    unchanged: int
    sold_out: int
    flags: list[str]

    @classmethod
    def of(cls, row: ManagerQuarter13F) -> FundQuarter:
        return cls.model_validate(row, from_attributes=True)


class FundFiling(BaseModel):
    accession: str
    form_type: str
    #: holdings | notice | combination
    report_type: str
    filed_date: date
    public_date: date
    url: str | None
    amendment_no: int | None
    #: original | restatement | new_holdings, as applied
    effective_type: str | None
    #: Part of the current report (not replaced by a later filing).
    current: bool
    entry_total: int | None
    value_total: int | None
    confidential_omitted: bool | None
    #: Dollars per unit of the reported values (1000 before 2023) and the unit correction.
    value_unit: int
    unit_fix: float
    flags: list[str]

    @classmethod
    def of(cls, info: funds.FilingInfo) -> FundFiling:
        f, form = info.filing, info.form
        return cls(
            accession=f.accession,
            form_type=f.form_type,
            report_type=form.report_type,
            filed_date=f.filed_date,
            public_date=f.public_date,
            url=f.url,
            amendment_no=form.amendment_no,
            effective_type=form.effective_type,
            current=f.superseded_by_id is None,
            entry_total=form.entry_total,
            value_total=form.value_total,
            confidential_omitted=form.confidential_omitted,
            value_unit=form.value_unit,
            unit_fix=form.unit_fix,
            flags=list(form.flags or []),
        )


class Notice(BaseModel):
    """The manager's latest 13F notice: its holdings are reported by other managers."""

    quarter: date
    public_date: date
    reported_by: list[OtherManager]


class ManagerDetail(FilerRef):
    sec_url: str
    file_number: str | None
    #: Other managers included in the latest holdings report.
    included_managers: list[OtherManager]
    notice: Notice | None
    #: Newest first.
    quarters: list[FundQuarter]
    #: The latest quarter's summaries are out of date: a rebuild is due.
    rebuild_pending: bool
    #: The filer also files Forms 3, 4, 5 (it has an insider page).
    has_insider_filings: bool


def _manager(db: DbSession, cik: str) -> Filer:
    manager = funds.find_manager(db, cik)
    if manager is None:
        raise HTTPException(status_code=404, detail="No 13F filer with this CIK")
    return manager


@router.get("/managers/{cik}", response_model=ManagerDetail)
def manager_detail(db: DbSession, cik: str) -> ManagerDetail:
    """A 13F manager: its quarters (newest first), other managers named, and its latest notice."""
    manager = _manager(db, cik)
    report = funds.latest_filing(db, manager.id, notices=False)
    notice = funds.latest_filing(db, manager.id, notices=True)
    latest = report or notice
    quarters = funds.quarters(db, manager.id)
    return ManagerDetail(
        **FilerRef.of(manager).model_dump(),
        sec_url=manager_sec_url(manager.cik),
        file_number=latest.form.file_number if latest else None,
        included_managers=[
            OtherManager.of(m) for m in (report.form.included_managers if report else [])
        ],
        notice=Notice(
            quarter=notice.form.quarter,
            public_date=notice.filing.public_date,
            reported_by=[OtherManager.of(m) for m in notice.form.other_managers],
        )
        if notice and (report is None or notice.form.quarter >= report.form.quarter)
        else None,
        quarters=[FundQuarter.of(q) for q in quarters],
        rebuild_pending=bool(quarters) and funds.rebuild_pending(db, quarters[0].quarter),
        has_insider_filings=funds.has_insider_filings(db, manager.id),
    )


class FundHolding(BaseModel):
    """One position in the quarter, with its change from the quarter before (13F-5). Values in
    dollars; ``weight`` is the share of the long value (shares and principal amounts only)."""

    #: ``T:<ticker>`` for CUSIPs linked to a priced security, else ``C:<cusip>``.
    position_key: str
    #: SH | PRN | CALL | PUT
    kind: str
    cusip: str | None
    ticker: str | None
    name: str | None
    title_of_class: str | None
    issuer_cik: str | None
    issuer_name: str | None
    shares: float
    value: float
    weight: float | None
    #: The quarter before, adjusted for splits by ``split_factor``.
    prev_shares: float
    prev_value: float
    #: new | added | reduced | unchanged | sold_out | first_report
    change: str
    change_shares: float | None
    change_pct: float | None
    split_factor: float


class HoldingsPage(BaseModel):
    quarter: date
    previous: date
    total: int
    items: list[FundHolding]
    #: The quarter's filings, oldest first (superseded ones too).
    filings: list[FundFiling]


def _quarter(db: DbSession, manager: Filer, quarter: date | None) -> date:
    if quarter is not None:
        return quarter_end(quarter)
    latest = funds.latest_quarter_of(db, manager.id)
    if latest is None:
        raise HTTPException(status_code=404, detail="No holdings reports for this manager")
    return latest


ChangeQuery = Annotated[
    list[str] | None,
    Query(description="new | added | reduced | unchanged | sold_out | first_report"),
]


def parse_changes(change: list[str] | None) -> list[str] | None:
    if not change:
        return None
    unknown = set(change) - set(derive.CHANGES)
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown change: {', '.join(sorted(unknown))}")
    return change


@router.get("/managers/{cik}/holdings", response_model=HoldingsPage)
def manager_holdings(
    db: DbSession,
    cik: str,
    quarter: Annotated[
        date | None, Query(description="Any day of the quarter (default: latest)")
    ] = None,
    kind: Kind | None = None,
    change: ChangeQuery = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: HoldingSort = HoldingSort.value,
    order: Annotated[str, Query(pattern="^(asc|desc)$")] = "desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> HoldingsPage:
    """The manager's positions in a quarter with their changes, paged and sorted on the server."""
    manager = _manager(db, cik)
    chosen = _quarter(db, manager, quarter)
    items, total = funds.holdings(
        db,
        manager.id,
        chosen,
        kind=kind,
        changes=parse_changes(change),
        q=q,
        sort=sort,
        descending=order == "desc",
        offset=offset,
        limit=limit,
    )
    return HoldingsPage(
        quarter=chosen,
        previous=derive.previous_quarter(chosen),
        total=total,
        items=[FundHolding.model_validate(h, from_attributes=True) for h in items],
        filings=[FundFiling.of(f) for f in funds.quarter_filings(db, manager.id, chosen)],
    )


_CSV_COLUMNS = [
    "quarter",
    "ticker",
    "name",
    "title_of_class",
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
    "issuer_cik",
]


@router.get(
    "/managers/{cik}/holdings.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def manager_holdings_csv(
    db: DbSession,
    cik: str,
    quarter: Annotated[date | None, Query()] = None,
    kind: Kind | None = None,
    change: ChangeQuery = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: HoldingSort = HoldingSort.value,
    order: Annotated[str, Query(pattern="^(asc|desc)$")] = "desc",
) -> StreamingResponse:
    """Every matching position of the quarter (up to 100,000) as CSV."""
    manager = _manager(db, cik)
    chosen = _quarter(db, manager, quarter)
    items, _ = funds.holdings(
        db,
        manager.id,
        chosen,
        kind=kind,
        changes=parse_changes(change),
        q=q,
        sort=sort,
        descending=order == "desc",
        limit=funds.CSV_LIMIT,
        paged=False,
    )

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_CSV_COLUMNS)
        for h in items:
            writer.writerow(
                [
                    chosen.isoformat(),
                    h.ticker,
                    h.name,
                    h.title_of_class,
                    h.cusip,
                    h.kind,
                    h.shares,
                    round(h.value, 2),
                    h.weight,
                    h.change,
                    h.prev_shares,
                    round(h.prev_value, 2),
                    h.change_shares,
                    h.change_pct,
                    h.split_factor,
                    h.issuer_cik,
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    name = f"carney-fund-{manager.cik}-{chosen.isoformat()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


class PositionPoint(BaseModel):
    """A position in one quarter, as reported (shares not adjusted for later splits)."""

    quarter: date
    kind: str
    shares: float
    value: float


@router.get("/managers/{cik}/positions", response_model=list[PositionPoint])
def manager_position(
    db: DbSession,
    cik: str,
    key: Annotated[str, Query(min_length=3, max_length=200, description="A position_key")],
) -> list[PositionPoint]:
    """One position's history across every quarter the manager reported it."""
    manager = _manager(db, cik)
    return [
        PositionPoint(quarter=p.quarter, kind=p.kind, shares=p.shares, value=p.value)
        for p in funds.position_history(db, manager.id, key)
    ]


class SectorWeight(BaseModel):
    #: SIC major group, or Unclassified.
    name: str
    value: float
    positions: int
    weight: float | None


@router.get("/managers/{cik}/sectors", response_model=list[SectorWeight])
def manager_sectors(
    db: DbSession,
    cik: str,
    quarter: Annotated[date | None, Query()] = None,
) -> list[SectorWeight]:
    """Long value by SIC major group, largest first."""
    manager = _manager(db, cik)
    chosen = _quarter(db, manager, quarter)
    return [
        SectorWeight(name=s.name, value=s.value, positions=s.positions, weight=s.weight)
        for s in funds.sectors(db, manager.id, chosen)
    ]
