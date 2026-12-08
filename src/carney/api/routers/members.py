"""Members of Congress (UI-5): who they are, their trades, how late they report them (CG-8), what
their trades imply they hold, and the returns after them; and report filers matched to no member,
to link by hand.

A member is addressed by Bioguide ID ("P000197") or carney's id. Amounts are ranges throughout
(CG-3): nothing here collapses one to a single number.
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

from carney.analytics.returns import HORIZONS, EventReturns
from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.congress import CongressDocumentInfo, CongressRow
from carney.api.routers.returns import HorizonReturn, ReturnStats, _rounded, _stats
from carney.api.schemas import IssuerRef, PoliticianRef
from carney.db.models import Politician
from carney.queries import congress as congress_queries
from carney.queries import entities
from carney.queries import members as queries
from carney.sources.prices.base import round_price

router = APIRouter(tags=["members"])

_REF = Annotated[str, Path(min_length=1, max_length=19, pattern=r"^[A-Za-z]?\d+$")]
CSV_LIMIT = 20_000


def _member(db: DbSession, ref: str) -> Politician:
    found = queries.find_member(db, ref)
    if found is None:
        raise HTTPException(status_code=404, detail="No member of Congress with this ID")
    return found


# --- the member ----------------------------------------------------------------------------------


class Term(BaseModel):
    #: house | senate
    chamber: str
    state: str
    district: int | None
    party: str | None
    start: date
    end: date


class Committee(BaseModel):
    code: str
    name: str
    chamber: str
    title: str | None
    as_of: date


class LagBucket(BaseModel):
    #: Days from the trade to the report, such as "91+".
    label: str
    rows: int


class LagStats(BaseModel):
    """Days from each trade to the report that disclosed it, one per row (CG-8)."""

    count: int
    median: float | None
    mean: float | None
    p90: float | None
    #: Rows reported after ``late_days`` (45 by the STOCK Act).
    late: int
    late_share: float | None
    late_days: int
    buckets: list[LagBucket]

    @classmethod
    def of(cls, s: queries.LagStats) -> LagStats:
        return cls(
            count=s.count,
            median=s.median,
            mean=None if s.mean is None else round(s.mean, 1),
            p90=s.p90,
            late=s.late,
            late_share=None if s.late_share is None else round(s.late_share, 4),
            late_days=s.late_days,
            buckets=[LagBucket(label=label, rows=rows) for label, rows in s.buckets],
        )


class MemberDetail(BaseModel):
    politician: PoliticianRef
    #: Also known as (the name members go by, when it differs).
    nickname: str | None
    #: Serving now.
    current: bool
    terms: list[Term]
    #: Current committee membership only: the only list freely available (CG-7).
    committees: list[Committee]
    reports: int
    #: Rows as they stand: not superseded by an amendment, hidden or corrected.
    transactions: int
    latest_filed: date | None
    lag: LagStats
    #: Reports carney couldn't read and nobody has entered rows for (CG-4).
    unparsed: list[CongressDocumentInfo]


@router.get("/members/{ref}", response_model=MemberDetail)
def get_member(db: DbSession, settings: SettingsDep, ref: _REF) -> MemberDetail:
    """A member of Congress by Bioguide ID or id."""
    p = _member(db, ref)
    s = queries.member_summary(db, p)
    return MemberDetail(
        politician=PoliticianRef.of(p),
        nickname=p.nickname,
        current=p.current,
        terms=[
            Term(
                chamber=t.chamber,
                state=t.state,
                district=t.district,
                party=t.party,
                start=t.start,
                end=t.end,
            )
            for t in s.terms
        ],
        committees=[
            Committee(
                code=c.committee_code,
                name=c.committee_name,
                chamber=c.chamber,
                title=c.title,
                as_of=c.as_of,
            )
            for c in s.committees
        ],
        reports=s.reports,
        transactions=s.transactions,
        latest_filed=s.latest_filed,
        lag=LagStats.of(queries.lag_stats(db, p.id, late_days=settings.congress.late_days)),
        unparsed=[
            CongressDocumentInfo.of(congress_queries.DocumentRow(f, d, p, 0)) for f, d in s.unparsed
        ],
    )


# --- trades -------------------------------------------------------------------------------------


class MemberTrade(CongressRow):
    #: The report: house | senate, its DocID, filing date and the original.
    source: str
    doc_id: str
    filed_date: date
    url: str | None
    #: Who reported it.
    politician: PoliticianRef

    @classmethod
    def of_row(cls, row: queries.TradeRow) -> MemberTrade:
        base = CongressRow.of(congress_queries.TxnView(row.txn, row.asset, row.issuer, True))
        return cls(
            **base.model_dump(),
            source=row.filing.source,
            doc_id=row.filing.accession,
            filed_date=row.filing.filed_date,
            url=row.filing.url,
            politician=PoliticianRef.of(row.politician),
        )


class MemberTradePage(BaseModel):
    items: list[MemberTrade]
    total: int


TxnTypeFilter = Literal["purchase", "sale", "partial_sale", "exchange"]
OwnerFilter = Literal["self", "spouse", "joint", "dependent"]
ClassFilter = Literal["stock", "etf", "option", "fund", "bond", "government", "crypto", "other"]


def _filters(
    txn_type: TxnTypeFilter | None,
    owner: OwnerFilter | None,
    asset_class: ClassFilter | None,
    late: bool,
) -> queries.TradeFilter:
    return queries.TradeFilter(txn_type=txn_type, owner=owner, asset_class=asset_class, late=late)


@router.get("/members/{ref}/trades", response_model=MemberTradePage)
def member_trades(
    db: DbSession,
    ref: _REF,
    txn_type: Annotated[
        TxnTypeFilter | None, Query(description="sale includes partial sales")
    ] = None,
    owner: OwnerFilter | None = None,
    asset_class: ClassFilter | None = None,
    late: bool = False,
    sort: queries.TradeSort = "txn_date",
    order: Literal["asc", "desc"] = "desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> MemberTradePage:
    """The member's trades as they stand, the latest first."""
    p = _member(db, ref)
    rows, total = queries.member_trades(
        db,
        p.id,
        filters=_filters(txn_type, owner, asset_class, late),
        sort=sort,
        order=order,
        offset=offset,
        limit=limit,
    )
    return MemberTradePage(items=[MemberTrade.of_row(r) for r in rows], total=total)


_CSV_COLUMNS = (
    "member",
    "bioguide_id",
    "chamber",
    "source",
    "doc_id",
    "filed_date",
    "txn_date",
    "lag_days",
    "late",
    "owner",
    "txn_type",
    "asset_text",
    "stated_ticker",
    "asset_class",
    "ticker",
    "issuer_cik",
    "amount_low",
    "amount_high",
    "amount_text",
    "filing_status",
    "method",
    "description",
    "comment",
    "flags",
    "url",
)


def _csv_lines(rows: list[queries.TradeRow]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(_CSV_COLUMNS)
    for r in rows:
        t, a, p = r.txn, r.asset, r.politician
        writer.writerow(
            [
                p.full_name,
                p.bioguide_id,
                p.chamber,
                r.filing.source,
                r.filing.accession,
                r.filing.filed_date.isoformat(),
                t.txn_date.isoformat(),
                t.lag_days,
                "yes" if t.late else "",
                t.owner,
                t.txn_type,
                t.asset_text,
                t.stated_ticker,
                t.asset_class,
                a.ticker if a is not None and a.status == "mapped" else "",
                r.issuer.cik if r.issuer else "",
                t.amount_low,
                "" if t.amount_high is None else t.amount_high,
                t.amount_text,
                t.filing_status,
                t.method,
                t.description,
                t.comment,
                " ".join(t.flags or []),
                r.filing.url,
            ]
        )
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()


@router.get(
    "/members/{ref}/trades.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def member_trades_csv(
    db: DbSession,
    ref: _REF,
    txn_type: TxnTypeFilter | None = None,
    owner: OwnerFilter | None = None,
    asset_class: ClassFilter | None = None,
    late: bool = False,
) -> StreamingResponse:
    """The member's trades as CSV; an open-ended amount ("Over $X") has no amount_high."""
    p = _member(db, ref)
    rows, _ = queries.member_trades(
        db, p.id, filters=_filters(txn_type, owner, asset_class, late), limit=CSV_LIMIT
    )
    name = f"carney-member-{p.bioguide_id or p.id}-trades.csv"
    return StreamingResponse(
        _csv_lines(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# --- trades by every member (feed, company page, screener) --------------------------------------


class CongressTradeQuery(BaseModel):
    """Which trades: every filter is optional, and they combine."""

    model_config = {"extra": "forbid"}

    member: str | None = Field(None, description="A member's Bioguide ID or id")
    issuer: str | None = Field(None, description="A company's CIK")
    chamber: Literal["house", "senate"] | None = None
    txn_type: TxnTypeFilter | None = Field(None, description="sale includes partial sales")
    owner: OwnerFilter | None = None
    asset_class: ClassFilter | None = None
    late: bool = False
    min_amount: int | None = Field(
        None, ge=0, description="At least this at the amount range's low end"
    )
    since: date | None = Field(None, description="Reports filed on or after (the public date)")
    until: date | None = Field(None, description="Reports filed on or before")


class CongressTradeOrder(CongressTradeQuery):
    sort: queries.TradeSort = "filed_date"
    order: Literal["asc", "desc"] = "desc"


class CongressTradePageQuery(CongressTradeOrder):
    offset: int = Field(0, ge=0)
    limit: int = Field(50, ge=1, le=200)


def _trade_filter(db: DbSession, q: CongressTradeQuery) -> queries.TradeFilter | None:
    """The query as a filter; None when the member or company doesn't exist (nothing matches)."""
    politician_id = issuer_id = None
    if q.member is not None:
        p = queries.find_member(db, q.member)
        if p is None:
            return None
        politician_id = p.id
    if q.issuer is not None:
        issuer = entities.find_issuer(db, q.issuer)
        if issuer is None:
            return None
        issuer_id = issuer.id
    return queries.TradeFilter(
        txn_type=q.txn_type,
        owner=q.owner,
        asset_class=q.asset_class,
        late=q.late,
        politician_id=politician_id,
        issuer_id=issuer_id,
        chamber=q.chamber,
        min_amount=q.min_amount,
        since=q.since,
        until=q.until,
    )


@router.get("/congress/trades", response_model=MemberTradePage)
def congress_trades(
    db: DbSession,
    q: Annotated[CongressTradePageQuery, Query()],
) -> MemberTradePage:
    """Trades as they stand, by every member: the latest reports first, or the largest amounts
    first (``sort=amount``: by the range's high end, an open-ended range above a bounded one)."""
    f = _trade_filter(db, q)
    if f is None:
        return MemberTradePage(items=[], total=0)
    rows, total = queries.congress_trades(
        db, filters=f, sort=q.sort, order=q.order, offset=q.offset, limit=q.limit
    )
    return MemberTradePage(items=[MemberTrade.of_row(r) for r in rows], total=total or 0)


@router.get(
    "/congress/trades.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def congress_trades_csv(
    db: DbSession,
    q: Annotated[CongressTradeOrder, Query()],
) -> StreamingResponse:
    """The matching trades as CSV (at most 20,000 rows)."""
    f = _trade_filter(db, q)
    rows = (
        []
        if f is None
        else queries.congress_trades(
            db, filters=f, sort=q.sort, order=q.order, limit=CSV_LIMIT, count=False
        )[0]
    )
    return StreamingResponse(
        _csv_lines(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="carney-congress-trades.csv"'},
    )


# --- implied holdings ---------------------------------------------------------------------------


class Holding(BaseModel):
    asset_key: str
    asset_text: str
    asset_class: str
    ticker: str | None
    issuer: IssuerRef | None
    #: Net cost still held, as a range: high is None when a purchase had no upper bound.
    low: int
    high: int | None
    buys: int
    sells: int
    first_txn: date
    last_txn: date


class Holdings(BaseModel):
    """Positions implied by the member's purchases and sales since carney's start date: cost
    ranges, not market values, and blind to anything held before then."""

    since: date
    items: list[Holding]
    #: Assets bought and since sold in full.
    closed: int


@router.get("/members/{ref}/holdings", response_model=Holdings)
def member_holdings(db: DbSession, settings: SettingsDep, ref: _REF) -> Holdings:
    p = _member(db, ref)
    held, closed = queries.implied_holdings(db, p.id)
    return Holdings(
        since=settings.general.start_date,
        closed=closed,
        items=[
            Holding(
                asset_key=h.asset_key,
                asset_text=h.asset_text,
                asset_class=h.asset_class,
                ticker=h.ticker,
                issuer=IssuerRef.of(h.issuer) if h.issuer else None,
                low=h.low,
                high=h.high,
                buys=h.buys,
                sells=h.sells,
                first_txn=h.first_txn,
                last_txn=h.last_txn,
            )
            for h in held
        ],
    )


# --- returns ------------------------------------------------------------------------------------

Side = Literal["buy", "sell"]


class EntryReturns(BaseModel):
    #: ok | pending (no trading day since) | no_prices
    status: str
    entry_date: date | None
    entry_price: float | None
    returns: list[HorizonReturn]

    @classmethod
    def of(cls, r: EventReturns) -> EntryReturns:
        return cls(
            status=r.status,
            entry_date=r.entry_date,
            entry_price=None if r.entry_price is None else round_price(r.entry_price),
            returns=[
                HorizonReturn(
                    days=h.days,
                    status=h.status,
                    exit_date=h.exit_date,
                    ret=_rounded(h.ret),
                    benchmark=_rounded(h.benchmark),
                    excess=_rounded(h.excess),
                )
                for h in r.horizons
            ],
        )


class MemberTradeReturns(BaseModel):
    """One report's purchases (or sales) of one security, and the returns after them."""

    ticker: str | None
    issuer: IssuerRef | None
    source: str
    doc_id: str
    url: str | None
    filed_date: date
    side: Side
    first_txn_date: date
    last_txn_date: date
    rows: int
    #: The rows' amounts summed, as a range (high None when one is open-ended).
    amount_low: int
    amount_high: int | None
    #: From the first open after the filing date: what copying the report could have got.
    filed: EntryReturns
    #: From the first open on or after the trade date: not achievable by anyone copying;
    #: the gap to ``filed`` is what the reporting delay cost.
    traded: EntryReturns


class MemberReturnSummary(BaseModel):
    """Returns at one horizon after one side's events that have both returns there."""

    side: Side
    days: int
    filed: ReturnStats
    filed_excess: ReturnStats
    traded: ReturnStats
    traded_excess: ReturnStats


class MemberReturns(BaseModel):
    benchmark: str | None
    benchmarks: list[str]
    horizons: list[int]
    events: list[MemberTradeReturns]
    summary: list[MemberReturnSummary]


@router.get("/members/{ref}/returns", response_model=MemberReturns)
def member_returns(
    db: DbSession,
    settings: SettingsDep,
    ref: _REF,
    benchmark: str | None = Query(None, description="One of the configured benchmarks"),
) -> MemberReturns:
    """Returns after the member's purchases and sales of priced securities, from the filing
    date and (not achievable) from the trade date."""
    p = _member(db, ref)
    benchmarks = settings.prices.benchmarks
    chosen = benchmark.upper() if benchmark else (benchmarks[0] if benchmarks else None)
    if chosen is not None and chosen not in benchmarks:
        raise HTTPException(
            status_code=422, detail=f"benchmark must be one of {', '.join(benchmarks)}"
        )
    found = queries.member_returns(db, p.id, benchmark=chosen, horizons=HORIZONS)

    collected: dict[tuple[str, int], tuple[list[float], ...]] = {
        (side, h): ([], [], [], []) for side in ("buy", "sell") for h in HORIZONS
    }
    events = []
    for item in found.events:
        e = item.event
        # Paired: an event counts at a horizon only when both entries have a return there, so
        # the gap between them is the delay's cost on the same trades.
        for f, t in zip(item.filed.horizons, item.traded.horizons, strict=True):
            if f.ret is None or t.ret is None:
                continue
            lists = collected[(e.side, f.days)]
            lists[0].append(f.ret)
            lists[2].append(t.ret)
            if f.excess is not None and t.excess is not None:
                lists[1].append(f.excess)
                lists[3].append(t.excess)
        events.append(
            MemberTradeReturns(
                ticker=e.security.ticker,
                issuer=IssuerRef.of(e.issuer) if e.issuer else None,
                source=e.filing.source,
                doc_id=e.filing.accession,
                url=e.filing.url,
                filed_date=e.filing.filed_date,
                side=e.side,  # type: ignore[arg-type]
                first_txn_date=e.first_txn,
                last_txn_date=e.last_txn,
                rows=e.rows,
                amount_low=e.low,
                amount_high=e.high,
                filed=EntryReturns.of(item.filed),
                traded=EntryReturns.of(item.traded),
            )
        )
    return MemberReturns(
        benchmark=found.benchmark,
        benchmarks=benchmarks,
        horizons=list(HORIZONS),
        events=events,
        summary=[
            MemberReturnSummary(
                side=side,  # type: ignore[arg-type]
                days=h,
                filed=_stats(lists[0]),
                filed_excess=_stats(lists[1]),
                traded=_stats(lists[2]),
                traded_excess=_stats(lists[3]),
            )
            for (side, h), lists in collected.items()
        ],
    )


# --- report filers matched to no member ---------------------------------------------------------


class UnmatchedFiler(BaseModel):
    politician: PoliticianRef
    reports: int
    latest_filed: date | None


class LinkBody(BaseModel):
    #: The member's Bioguide ID or id.
    member: Annotated[str, Field(min_length=1, max_length=19)]


class LinkResult(BaseModel):
    member: PoliticianRef
    #: Reports moved to the member.
    moved: int


@router.get("/congress/filers", response_model=list[UnmatchedFiler])
def unmatched_filers(db: DbSession) -> list[UnmatchedFiler]:
    """Report filers matched to no member, the most reports first: link each to a member."""
    return [
        UnmatchedFiler(
            politician=PoliticianRef.of(f.politician),
            reports=f.reports,
            latest_filed=f.latest_filed,
        )
        for f in queries.unmatched_filers(db)
    ]


@router.post("/congress/filers/{filer_id}/link", response_model=LinkResult)
def link_filer(db: DbSession, filer_id: int, body: LinkBody) -> LinkResult:
    """Say who an unmatched filer is: their reports and rows move to that member, and later
    reports filed under this name go there too."""
    filer = db.get(Politician, filer_id)
    if filer is None or filer.bioguide_id is not None or filer.merged_into_id is not None:
        raise HTTPException(status_code=404, detail="No unmatched filer with this id")
    member = queries.find_member(db, body.member)
    if member is None or member.bioguide_id is None:
        raise HTTPException(
            status_code=422,
            detail=[
                {"loc": ["body", "member"], "msg": "No member with this ID", "type": "value_error"}
            ],
        )
    moved = queries.link_filer(db, filer, member)
    db.commit()
    return LinkResult(member=PoliticianRef.of(member), moved=moved)
