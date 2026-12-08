"""Screeners (UI-7). The 13F consensus screener (AN-3): which securities managers held, bought,
sold and newly opened most in a quarter, read from the rebuilt ``security_quarter_13f``. Insider
clusters (AN-1): several insiders, or the CEO or CFO, buying in the open market within a window."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from carney.analytics.clusters import Rule, clusters
from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.insider import _text
from carney.api.schemas import IssuerRef
from carney.db.models import Filer, Issuer
from carney.queries import consensus
from carney.queries.consensus import View
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.model import quarter_end

router = APIRouter(tags=["screeners"])


class Completeness(BaseModel):
    """How many of the quarter's reports are in. 13F reports are due 45 days after the quarter's
    end, so a recent quarter's numbers move as filings arrive."""

    deadline: date
    days_since_end: int
    past_deadline: bool
    #: Managers with a report for the quarter, and for the quarter before.
    managers: int
    previous_managers: int
    #: The latest quarter past its deadline with reports in numbers (the default).
    latest_complete: date | None


class ConsensusRow(BaseModel):
    """A security in the quarter, by kind. Holder counts are managers; ``bought`` and ``sold``
    are dollars traded by managers that filed both quarters, at each one's implied price
    (a sale capped at the position's value the quarter before)."""

    #: ``T:<ticker>`` for CUSIPs linked to a priced security, else ``C:<cusip>``.
    position_key: str
    kind: str
    cusip: str | None
    ticker: str | None
    name: str | None
    issuer_cik: str | None
    holders: int
    prev_holders: int
    new_holders: int
    added: int
    reduced: int
    unchanged: int
    sold_out: int
    first_report: int
    shares: float
    #: The quarter before, adjusted for splits by ``split_factor``.
    prev_shares: float
    value: float
    prev_value: float
    bought: float
    sold: float
    net: float
    split_factor: float
    flags: list[str]

    @classmethod
    def of(cls, row: dict[str, Any]) -> ConsensusRow:
        return cls(**row, net=row["bought"] - row["sold"])


class ConsensusPage(BaseModel):
    quarter: date
    previous: date
    view: View
    kind: str
    completeness: Completeness
    #: Quarters with summaries, newest first.
    quarters: list[date]
    total: int
    items: list[ConsensusRow]


def _today() -> date:
    return datetime.now(EASTERN).date()


def _chosen(db: DbSession, quarter: date | None) -> date:
    if quarter is not None:
        return quarter_end(quarter)
    found = consensus.default_quarter(db, _today())
    if found is None:
        raise HTTPException(status_code=404, detail="No 13F quarters are summarized yet")
    return found


KindQuery = Annotated[
    str, Query(pattern="^(SH|PRN|CALL|PUT)$", description="SH | PRN | CALL | PUT")
]
QuarterQuery = Annotated[
    date | None, Query(description="Any day of the quarter (default: the latest complete one)")
]
MinHolders = Annotated[
    int,
    Query(ge=1, le=10_000, description="Fewest holders (for the new view: new holders)"),
]


@router.get("/screeners/13f", response_model=ConsensusPage)
def consensus_screener(
    db: DbSession,
    quarter: QuarterQuery = None,
    view: View = View.held,
    kind: KindQuery = "SH",
    min_holders: MinHolders = 1,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ConsensusPage:
    """Securities by how many managers held them (held), net dollars bought (bought) or sold
    (sold), or how many opened a new position (new)."""
    chosen = _chosen(db, quarter)
    rows, total = consensus.screen(
        db, chosen, view, kind=kind, min_holders=min_holders, offset=offset, limit=limit
    )
    found = consensus.completeness(db, chosen, _today())
    return ConsensusPage(
        quarter=chosen,
        previous=derive.previous_quarter(chosen),
        view=view,
        kind=kind,
        completeness=Completeness(
            deadline=found.deadline,
            days_since_end=found.days_since_end,
            past_deadline=found.past_deadline,
            managers=found.managers,
            previous_managers=found.previous_managers,
            latest_complete=found.latest_complete,
        ),
        quarters=consensus.quarters(db),
        total=total,
        items=[ConsensusRow.of(r) for r in rows],
    )


_CSV_COLUMNS = [
    "quarter",
    "ticker",
    "name",
    "cusip",
    "kind",
    "holders",
    "prev_holders",
    "new_holders",
    "added",
    "reduced",
    "unchanged",
    "sold_out",
    "first_report",
    "shares",
    "prev_shares_split_adjusted",
    "value_usd",
    "prev_value_usd",
    "bought_usd",
    "sold_usd",
    "net_usd",
    "split_factor",
    "flags",
    "issuer_cik",
]


@router.get(
    "/screeners/13f.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def consensus_screener_csv(
    db: DbSession,
    quarter: QuarterQuery = None,
    view: View = View.held,
    kind: KindQuery = "SH",
    min_holders: MinHolders = 1,
) -> StreamingResponse:
    """Every matching security (up to 100,000) as CSV."""
    chosen = _chosen(db, quarter)
    rows, _ = consensus.screen(
        db, chosen, view, kind=kind, min_holders=min_holders, limit=consensus.CSV_LIMIT
    )

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_CSV_COLUMNS)
        for r in rows:
            writer.writerow(
                [
                    chosen.isoformat(),
                    r["ticker"],
                    r["name"],
                    r["cusip"],
                    r["kind"],
                    r["holders"],
                    r["prev_holders"],
                    r["new_holders"],
                    r["added"],
                    r["reduced"],
                    r["unchanged"],
                    r["sold_out"],
                    r["first_report"],
                    r["shares"],
                    r["prev_shares"],
                    round(r["value"], 2),
                    round(r["prev_value"], 2),
                    round(r["bought"], 2),
                    round(r["sold"], 2),
                    round(r["bought"] - r["sold"], 2),
                    r["split_factor"],
                    " ".join(r["flags"] or []),
                    r["issuer_cik"],
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    name = f"carney-13f-{view.value}-{kind}-{chosen.isoformat()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# --- insider clusters (AN-1) -----------------------------------------------------------------


class ClusterBuyer(BaseModel):
    filer_cik: str
    name: str
    officer_title: str | None
    #: ceo and/or cfo, read from the officer title.
    chief: list[str]


class ClusterFiling(BaseModel):
    """A filing of open-market purchases in the cluster's window."""

    accession: str
    url: str | None
    public_date: date
    accepted_at: datetime | None
    #: Dollars bought (shares, open market; planned trades only when included).
    value: float
    buyers: list[ClusterBuyer]


class ClusterRow(BaseModel):
    issuer: IssuerRef
    #: When the filing that completed the cluster became public: a reader could act from the
    #: next open (BT-1).
    public_date: date
    accepted_at: datetime | None
    #: The window's first public date.
    first_date: date
    #: insiders (enough insiders and dollars) | ceo_cfo (a CEO or CFO bought enough) | both
    trigger: str
    #: Distinct insiders and dollars bought in the window up to the completing filing.
    insiders: int
    value: float
    #: The CEOs and CFOs among the buyers.
    chiefs: list[str]
    #: The window's filings, the completing one last.
    filings: list[ClusterFiling]


class ClusterRule(BaseModel):
    min_insiders: int
    min_value: float
    window_days: int
    ceo_cfo_value: float
    include_planned: bool
    include_ten_percent: bool


class ClusterPage(BaseModel):
    since: date
    until: date
    rule: ClusterRule
    total: int
    items: list[ClusterRow]


def _cluster_query(
    db: DbSession,
    settings: SettingsDep,
    since: date | None,
    until: date | None,
    min_insiders: int | None,
    min_value: float | None,
    window_days: int | None,
    ceo_cfo_value: float | None,
    include_planned: bool | None,
    include_ten_percent: bool | None,
) -> tuple[date, date, Rule, list[ClusterRow]]:
    defaults = settings.analytics.clusters
    rule = Rule(
        min_insiders=defaults.min_insiders if min_insiders is None else min_insiders,
        min_value=defaults.min_value if min_value is None else min_value,
        window_days=defaults.window_days if window_days is None else window_days,
        ceo_cfo_value=defaults.ceo_cfo_value if ceo_cfo_value is None else ceo_cfo_value,
        include_planned=defaults.include_planned if include_planned is None else include_planned,
        include_ten_percent=(
            defaults.include_ten_percent if include_ten_percent is None else include_ten_percent
        ),
    )
    end = until or _today()
    start = since or end - timedelta(days=90)
    if start > end:
        raise HTTPException(status_code=422, detail="since is after until")
    if (end - start).days > 366 * 7:
        raise HTTPException(status_code=422, detail="choose at most seven years")
    found = clusters(db, start, end, rule)
    issuers = {
        i.id: i
        for i in db.scalars(select(Issuer).where(Issuer.id.in_({c.issuer_id for c in found})))
    }
    filer_ids = {b.filer_id for c in found for e in c.events for b in e.buyers}
    ciks = dict(db.execute(select(Filer.id, Filer.cik).where(Filer.id.in_(filer_ids))).all())
    rows = [
        ClusterRow(
            issuer=IssuerRef.of(issuers[c.issuer_id]),
            public_date=c.public_date,
            accepted_at=c.accepted_at,
            first_date=c.first_date,
            trigger=c.trigger,
            insiders=c.insiders,
            value=c.value,
            chiefs=c.chiefs,
            filings=[
                ClusterFiling(
                    accession=e.accession,
                    url=e.url,
                    public_date=e.public_date,
                    accepted_at=e.accepted_at,
                    value=e.value,
                    buyers=[
                        ClusterBuyer(
                            filer_cik=ciks[b.filer_id],
                            name=b.name,
                            officer_title=b.title,
                            chief=sorted(b.chief),
                        )
                        for b in e.buyers
                    ],
                )
                for e in c.events
            ],
        )
        for c in found
    ]
    rows.sort(key=lambda r: (r.public_date, r.value), reverse=True)
    return start, end, rule, rows


ClusterSince = Annotated[
    date | None, Query(description="First public date of completion (default: 90 days ago)")
]
ClusterUntil = Annotated[date | None, Query(description="Last public date (default: today)")]
MinInsiders = Annotated[int | None, Query(ge=1, le=50, description="Default from config")]
MinValue = Annotated[float | None, Query(ge=0, description="Default from config")]
WindowDays = Annotated[int | None, Query(ge=1, le=365, description="Default from config")]
ChiefValue = Annotated[
    float | None, Query(ge=0, description="CEO/CFO rule's dollars; 0 turns it off")
]


@router.get("/screeners/insider-clusters", response_model=ClusterPage)
def insider_clusters(
    db: DbSession,
    settings: SettingsDep,
    since: ClusterSince = None,
    until: ClusterUntil = None,
    min_insiders: MinInsiders = None,
    min_value: MinValue = None,
    window_days: WindowDays = None,
    ceo_cfo_value: ChiefValue = None,
    include_planned: bool | None = None,
    include_ten_percent: bool | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ClusterPage:
    """Insider clusters (AN-1, UI-7) completed between two public dates, latest first."""
    start, end, rule, rows = _cluster_query(
        db,
        settings,
        since,
        until,
        min_insiders,
        min_value,
        window_days,
        ceo_cfo_value,
        include_planned,
        include_ten_percent,
    )
    return ClusterPage(
        since=start,
        until=end,
        rule=ClusterRule(**rule.__dict__),
        total=len(rows),
        items=rows[offset : offset + limit],
    )


_CLUSTER_COLUMNS = [
    "public_date",
    "ticker",
    "company",
    "cik",
    "trigger",
    "insiders",
    "value",
    "first_date",
    "chiefs",
    "filings",
]


@router.get(
    "/screeners/insider-clusters.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def insider_clusters_csv(
    db: DbSession,
    settings: SettingsDep,
    since: ClusterSince = None,
    until: ClusterUntil = None,
    min_insiders: MinInsiders = None,
    min_value: MinValue = None,
    window_days: WindowDays = None,
    ceo_cfo_value: ChiefValue = None,
    include_planned: bool | None = None,
    include_ten_percent: bool | None = None,
) -> StreamingResponse:
    """Every matching cluster as CSV."""
    start, end, _, rows = _cluster_query(
        db,
        settings,
        since,
        until,
        min_insiders,
        min_value,
        window_days,
        ceo_cfo_value,
        include_planned,
        include_ten_percent,
    )

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_CLUSTER_COLUMNS)
        for r in rows:
            writer.writerow(
                [
                    r.public_date.isoformat(),
                    _text(r.issuer.ticker),
                    _text(r.issuer.name),
                    r.issuer.cik,
                    r.trigger,
                    r.insiders,
                    round(r.value, 2),
                    r.first_date.isoformat(),
                    _text("; ".join(r.chiefs)),
                    " ".join(f.accession for f in r.filings),
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    name = f"carney-insider-clusters-{start.isoformat()}-{end.isoformat()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
