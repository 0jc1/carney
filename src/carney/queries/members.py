"""Members of Congress and their trades (UI-5, CG-3, CG-8).

Every query here counts rows as they stand (``loader.current_rows``): not superseded by an
amendment, not hidden, and not replaced by a correction entered by hand. Amounts stay ranges.
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal

from sqlalchemy import Select, case, func, select
from sqlalchemy.orm import Session

from carney.analytics.returns import (
    HORIZONS,
    EventReturns,
    earliest_entry,
    forward_returns,
    no_prices,
)
from carney.db.models import (
    CongressAssetMap,
    CongressDocument,
    CongressTxn,
    Filing,
    Issuer,
    Politician,
    PoliticianCommittee,
    PoliticianTerm,
    PriceSeries,
    Security,
)
from carney.db.models.congress import FAILED, UNPARSED
from carney.queries.prices import SecurityPrices, security_by_ticker
from carney.queries.returns import load_series
from carney.sources.congress.loader import current_rows

_BIOGUIDE = re.compile(r"^[A-Z]\d{6}$")
BUY_TYPES = ("purchase",)
SELL_TYPES = ("sale", "partial_sale")


def find_member(session: Session, ref: str) -> Politician | None:
    """A member by Bioguide ID ("P000197") or carney's id; a filer linked to a member is that
    member."""
    ref = ref.strip()
    if _BIOGUIDE.match(ref.upper()):
        found = session.scalar(select(Politician).where(Politician.bioguide_id == ref.upper()))
    elif ref.isdigit() and len(ref) < 19:
        found = session.get(Politician, int(ref))
    else:
        return None
    if found is not None and found.merged_into_id is not None:
        return session.get(Politician, found.merged_into_id)
    return found


@dataclass
class MemberSummary:
    politician: Politician
    terms: list[PoliticianTerm]
    committees: list[PoliticianCommittee]
    reports: int
    transactions: int
    #: The latest report's filing date.
    latest_filed: date | None
    #: Reports carney couldn't read and nobody has entered rows for.
    unparsed: list[tuple[Filing, CongressDocument]]


def member_summary(session: Session, politician: Politician) -> MemberSummary:
    pid = politician.id
    reports, latest = session.execute(
        select(func.count(), func.max(Filing.filed_date))
        .select_from(CongressDocument)
        .join(Filing, Filing.id == CongressDocument.filing_id)
        .where(CongressDocument.politician_id == pid)
    ).one()
    transactions = session.scalar(
        select(func.count())
        .select_from(CongressTxn)
        .where(CongressTxn.politician_id == pid, *current_rows())
    )
    manual = (
        select(CongressTxn.id)
        .where(CongressTxn.filing_id == CongressDocument.filing_id, CongressTxn.method == "manual")
        .exists()
    )
    unparsed = session.execute(
        select(Filing, CongressDocument)
        .join(CongressDocument, CongressDocument.filing_id == Filing.id)
        .where(
            CongressDocument.politician_id == pid,
            CongressDocument.parse_status.in_([UNPARSED, FAILED]),
            ~manual,
        )
        .order_by(Filing.filed_date.desc())
    ).all()
    return MemberSummary(
        politician=politician,
        terms=list(
            session.scalars(
                select(PoliticianTerm)
                .where(PoliticianTerm.politician_id == pid)
                .order_by(PoliticianTerm.start.desc())
            )
        ),
        committees=list(
            session.scalars(
                select(PoliticianCommittee)
                .where(PoliticianCommittee.politician_id == pid)
                .order_by(PoliticianCommittee.committee_name, PoliticianCommittee.rank.nulls_last())
            )
        ),
        reports=reports or 0,
        transactions=transactions or 0,
        latest_filed=latest,
        unparsed=[(f, d) for f, d in unparsed],
    )


# --- trades -------------------------------------------------------------------------------------

TradeSort = Literal["txn_date", "filed_date", "amount", "lag"]


@dataclass(frozen=True)
class TradeFilter:
    txn_type: str | None = None
    owner: str | None = None
    asset_class: str | None = None
    #: Only trades reported late (CG-8).
    late: bool = False
    #: One member's trades (the member page).
    politician_id: int | None = None
    #: Trades in assets mapped to one company (the company page).
    issuer_id: int | None = None
    #: house | senate
    chamber: str | None = None
    #: At least this much at the range's low end ("Over $X" counts as X).
    min_amount: int | None = None
    #: Reports filed on or after / on or before (the date the trade became public).
    since: date | None = None
    until: date | None = None


@dataclass
class TradeRow:
    txn: CongressTxn
    filing: Filing
    asset: CongressAssetMap | None
    issuer: Issuer | None
    politician: Politician


def _trades(f: TradeFilter) -> Select:
    stmt = (
        select(CongressTxn, Filing, CongressAssetMap, Issuer, Politician)
        .join(Filing, Filing.id == CongressTxn.filing_id)
        .join(Politician, Politician.id == CongressTxn.politician_id)
        .outerjoin(CongressAssetMap, CongressAssetMap.asset_key == CongressTxn.asset_key)
        .outerjoin(Issuer, Issuer.id == CongressAssetMap.issuer_id)
        .where(*current_rows())
    )
    if f.politician_id is not None:
        stmt = stmt.where(CongressTxn.politician_id == f.politician_id)
    if f.issuer_id is not None:
        stmt = stmt.where(
            CongressAssetMap.issuer_id == f.issuer_id, CongressAssetMap.status == "mapped"
        )
    if f.txn_type == "sale":
        stmt = stmt.where(CongressTxn.txn_type.in_(SELL_TYPES))
    elif f.txn_type is not None:
        stmt = stmt.where(CongressTxn.txn_type == f.txn_type)
    if f.owner is not None:
        stmt = stmt.where(CongressTxn.owner == f.owner)
    if f.asset_class is not None:
        stmt = stmt.where(CongressTxn.asset_class == f.asset_class)
    if f.late:
        stmt = stmt.where(CongressTxn.late)
    if f.chamber is not None:
        # A report's filing source is its chamber.
        stmt = stmt.where(Filing.source == f.chamber)
    if f.min_amount is not None:
        stmt = stmt.where(CongressTxn.amount_low >= f.min_amount)
    if f.since is not None:
        stmt = stmt.where(Filing.filed_date >= f.since)
    if f.until is not None:
        stmt = stmt.where(Filing.filed_date <= f.until)
    return stmt


def congress_trades(
    session: Session,
    *,
    filters: TradeFilter = TradeFilter(),
    sort: TradeSort = "filed_date",
    order: Literal["asc", "desc"] = "desc",
    offset: int = 0,
    limit: int | None = 50,
    count: bool = True,
) -> tuple[list[TradeRow], int | None]:
    """A page of trades as they stand, by any member, and how many match in all.

    Sorting by amount puts the largest ranges first: by the high end, an open-ended amount
    ("Over $X") above any bounded one of the same low end, then by the low end.
    """
    if sort == "amount":
        high = func.coalesce(CongressTxn.amount_high, CongressTxn.amount_low * 2)
        keys = (high, CongressTxn.amount_low)
    else:
        keys = (
            {
                "txn_date": CongressTxn.txn_date,
                "filed_date": Filing.filed_date,
                "lag": CongressTxn.lag_days,
            }[sort],
        )
    ordered = [(k.desc() if order == "desc" else k.asc()).nulls_last() for k in keys]
    stmt = _trades(filters).order_by(*ordered, CongressTxn.txn_date.desc(), CongressTxn.id.desc())
    if limit is not None:
        stmt = stmt.offset(offset).limit(limit)
    rows = [TradeRow(*row) for row in session.execute(stmt).all()]
    total = (
        session.scalar(select(func.count()).select_from(_trades(filters).subquery()))
        if count
        else None
    )
    return rows, (total or 0) if count else None


def member_trades(
    session: Session,
    politician_id: int,
    *,
    filters: TradeFilter = TradeFilter(),
    sort: TradeSort = "txn_date",
    order: Literal["asc", "desc"] = "desc",
    offset: int = 0,
    limit: int | None = 50,
) -> tuple[list[TradeRow], int]:
    """A page of the member's trades, and how many match in all."""
    rows, total = congress_trades(
        session,
        filters=replace(filters, politician_id=politician_id),
        sort=sort,
        order=order,
        offset=offset,
        limit=limit,
    )
    return rows, total or 0


# --- reporting lag (CG-8) -------------------------------------------------------------------------

LAG_BUCKETS = ((0, 15), (16, 30), (31, 45), (46, 60), (61, 90), (91, None))


@dataclass
class LagStats:
    count: int
    median: float | None
    mean: float | None
    p90: float | None
    late: int
    late_days: int
    #: (label, rows) per bucket of days.
    buckets: list[tuple[str, int]] = field(default_factory=list)

    @property
    def late_share(self) -> float | None:
        return self.late / self.count if self.count else None


def lag_stats(session: Session, politician_id: int, *, late_days: int) -> LagStats:
    """How long the member takes to report trades: one value per trade row (CG-8)."""
    lags = [
        lag
        for lag in session.scalars(
            select(CongressTxn.lag_days).where(
                CongressTxn.politician_id == politician_id, *current_rows()
            )
        )
        if lag >= 0
    ]
    buckets = []
    for low, high in LAG_BUCKETS:
        label = f"{low}–{high}" if high is not None else f"{low}+"
        buckets.append((label, sum(1 for x in lags if x >= low and (high is None or x <= high))))
    if not lags:
        return LagStats(0, None, None, None, 0, late_days, buckets)
    p90 = statistics.quantiles(lags, n=10, method="inclusive")[8] if len(lags) > 1 else lags[0]
    return LagStats(
        count=len(lags),
        median=float(statistics.median(lags)),
        mean=float(statistics.fmean(lags)),
        p90=float(p90),
        late=sum(1 for x in lags if x > late_days),
        late_days=late_days,
        buckets=buckets,
    )


# --- holdings implied by trades -----------------------------------------------------------------


@dataclass
class ImpliedHolding:
    """What the member's trades in one asset add up to, as a cost range."""

    asset_key: str
    asset_text: str
    asset_class: str
    ticker: str | None
    issuer: Issuer | None
    #: The range of net cost still held: low is at least 0; high is None when a purchase had
    #: no upper bound ("Over $X").
    low: int
    high: int | None
    buys: int
    sells: int
    first_txn: date
    last_txn: date


def net_range(trades: Sequence[tuple[str, int, int | None]]) -> tuple[int, int | None]:
    """The cost range left after trades in order: (type, amount_low, amount_high).

    A purchase adds its range; a partial sale takes away at least its low and at most its high
    (so the held range widens); a full sale closes the position. Exchanges are left out.
    """
    low, high = 0, 0
    unbounded = False
    for kind, amount_low, amount_high in trades:
        if kind == "purchase":
            low += amount_low
            if amount_high is None:
                unbounded = True
            else:
                high += amount_high
        elif kind == "partial_sale":
            low = max(0, low - (amount_high if amount_high is not None else low))
            high = max(0, high - amount_low)
        elif kind == "sale":
            low, high, unbounded = 0, 0, False
    return low, None if unbounded else high


def implied_holdings(session: Session, politician_id: int) -> tuple[list[ImpliedHolding], int]:
    """Open positions implied by the member's purchases and sales, the largest first, and how
    many positions their trades closed. Only trades since carney's start date are known, so a
    sale of something bought before then can't be netted."""
    rows = session.execute(
        select(CongressTxn, CongressAssetMap, Issuer)
        .outerjoin(CongressAssetMap, CongressAssetMap.asset_key == CongressTxn.asset_key)
        .outerjoin(Issuer, Issuer.id == CongressAssetMap.issuer_id)
        .where(
            CongressTxn.politician_id == politician_id,
            CongressTxn.txn_type.in_([*BUY_TYPES, *SELL_TYPES]),
            *current_rows(),
        )
        .order_by(CongressTxn.asset_key, CongressTxn.txn_date, CongressTxn.id)
    ).all()
    by_asset: dict[str, list] = defaultdict(list)
    for row in rows:
        by_asset[row[0].asset_key].append(row)
    held, closed = [], 0
    for key, items in by_asset.items():
        txns = [t for t, _, _ in items]
        if not any(t.txn_type in BUY_TYPES for t in txns):
            # Sold without a purchase on record: bought before the start date.
            continue
        low, high = net_range([(t.txn_type, t.amount_low, t.amount_high) for t in txns])
        if high == 0:
            closed += 1
            continue
        _, asset, issuer = items[-1]
        mapped = asset is not None and asset.status == "mapped"
        held.append(
            ImpliedHolding(
                asset_key=key,
                asset_text=txns[-1].asset_text,
                asset_class=txns[-1].asset_class,
                ticker=asset.ticker if mapped else None,
                issuer=issuer,
                low=low,
                high=high,
                buys=sum(1 for t in txns if t.txn_type in BUY_TYPES),
                sells=sum(1 for t in txns if t.txn_type in SELL_TYPES),
                first_txn=txns[0].txn_date,
                last_txn=txns[-1].txn_date,
            )
        )
    held.sort(key=lambda h: (h.high is not None, -(h.high or 0), -h.low, h.asset_key))
    return held, closed


# --- returns after trades -----------------------------------------------------------------------


@dataclass
class TradeEvent:
    """One report's purchases (or sales) of one security."""

    filing: Filing
    security: Security
    issuer: Issuer | None
    side: str
    first_txn: date
    last_txn: date
    rows: int
    low: int
    high: int | None


@dataclass
class EventWithReturns:
    event: TradeEvent
    #: From the first open after the filing date: what copying the report could get.
    filed: EventReturns
    #: From the first open on or after the trade date: not achievable, the cost of the delay.
    traded: EventReturns


@dataclass
class MemberReturns:
    benchmark: str | None
    events: list[EventWithReturns]


def trade_events(session: Session, politician_id: int) -> list[TradeEvent]:
    """The member's purchases and sales of priced securities, one event per report, security
    and side, latest filed first."""
    side = case((CongressTxn.txn_type.in_(BUY_TYPES), "buy"), else_="sell").label("side")
    rows = session.execute(
        select(
            Filing,
            Security,
            Issuer,
            side,
            func.min(CongressTxn.txn_date),
            func.max(CongressTxn.txn_date),
            func.count(),
            func.sum(CongressTxn.amount_low),
            func.sum(CongressTxn.amount_high),
            func.count().filter(CongressTxn.amount_high.is_(None)),
        )
        .join(Filing, Filing.id == CongressTxn.filing_id)
        .join(CongressAssetMap, CongressAssetMap.asset_key == CongressTxn.asset_key)
        .join(Security, Security.id == CongressAssetMap.security_id)
        .outerjoin(Issuer, Issuer.id == Security.issuer_id)
        .where(
            CongressTxn.politician_id == politician_id,
            CongressTxn.txn_type.in_([*BUY_TYPES, *SELL_TYPES]),
            CongressAssetMap.status == "mapped",
            *current_rows(),
        )
        .group_by(Filing.id, Security.id, Issuer.id, side)
        .order_by(Filing.filed_date.desc(), Filing.id.desc(), Security.ticker)
    ).all()
    return [
        TradeEvent(
            filing=f,
            security=s,
            issuer=i,
            side=sd,
            first_txn=first,
            last_txn=last,
            rows=n,
            low=int(low),
            high=None if unbounded else int(high or 0),
        )
        for f, s, i, sd, first, last, n, low, high, unbounded in rows
    ]


def member_returns(
    session: Session,
    politician_id: int,
    *,
    benchmark: str | None,
    horizons: Sequence[int] = HORIZONS,
) -> MemberReturns:
    """Returns after each event: from the filing date (BT-1) and from the trade date."""
    events = trade_events(session, politician_id)
    statuses = dict(
        session.execute(
            select(PriceSeries.security_id, PriceSeries.status).where(
                PriceSeries.security_id.in_(sorted({e.security.id for e in events}))
            )
        ).all()
    )
    starts: dict[int, date] = {}
    for e in events:
        if statuses.get(e.security.id) == "ok":
            sid = e.security.id
            starts[sid] = min(starts.get(sid, e.first_txn), e.first_txn)
    bench: SecurityPrices | None = security_by_ticker(session, benchmark) if benchmark else None
    if bench is not None and (bench.series is None or bench.series.status != "ok"):
        bench = None
    if bench is not None and starts:
        starts[bench.security.id] = min(starts.values())
    series = load_series(session, starts)
    bench_series = series.get(bench.security.id) if bench else None
    if bench_series is not None and len(bench_series) == 0:
        bench_series = None
    market_last = bench_series.last_date if bench_series else None

    out = []
    for e in events:
        own = series.get(e.security.id)
        if own is None:
            out.append(EventWithReturns(e, no_prices(horizons), no_prices(horizons)))
            continue

        def measured(entry_from: date, own=own) -> EventReturns:
            return forward_returns(
                own,
                entry_from,
                benchmark=bench_series,
                market_last=market_last,
                horizons=horizons,
            )

        out.append(
            EventWithReturns(
                e,
                filed=measured(earliest_entry(e.filing.public_date, e.filing.accepted_at)),
                traded=measured(e.first_txn),
            )
        )
    return MemberReturns(benchmark=bench.security.ticker if bench else None, events=out)


# --- unmatched filers --------------------------------------------------------------------------


@dataclass
class UnmatchedFiler:
    politician: Politician
    reports: int
    latest_filed: date | None


def unmatched_filers(session: Session) -> list[UnmatchedFiler]:
    """Report filers matched to no member (and not linked to one by hand), the most reports
    first."""
    rows = session.execute(
        select(Politician, func.count(CongressDocument.filing_id), func.max(Filing.filed_date))
        .join(CongressDocument, CongressDocument.politician_id == Politician.id)
        .join(Filing, Filing.id == CongressDocument.filing_id)
        .where(Politician.bioguide_id.is_(None), Politician.merged_into_id.is_(None))
        .group_by(Politician.id)
        .order_by(func.count(CongressDocument.filing_id).desc(), Politician.last_name)
    ).all()
    return [UnmatchedFiler(p, n, latest) for p, n, latest in rows]


def link_filer(session: Session, filer: Politician, member: Politician) -> int:
    """Move an unmatched filer's reports and rows to a member, and send their later reports
    there too; returns how many reports moved."""
    from carney.sources.congress.loader import relink_amendments

    moved = (
        session.query(CongressDocument)
        .filter(CongressDocument.politician_id == filer.id)
        .update({CongressDocument.politician_id: member.id})
    )
    session.query(CongressTxn).filter(CongressTxn.politician_id == filer.id).update(
        {CongressTxn.politician_id: member.id}
    )
    filer.merged_into_id = member.id
    session.flush()
    relink_amendments(session, [member.id])
    return moved


# --- a company's Congress trades on its chart (UI-2) ---------------------------------------------


@dataclass
class IssuerCongressEvent:
    """One report's purchases (or sales) of one company's securities by one member."""

    filing: Filing
    politician: Politician
    side: str
    first_txn: date
    rows: int
    low: int
    high: int | None


def issuer_congress_events(session: Session, issuer_id: int) -> list[IssuerCongressEvent]:
    """Members' purchases and sales of assets mapped to the company, one per report, member and
    side, in trade-date order."""
    side = case((CongressTxn.txn_type.in_(BUY_TYPES), "buy"), else_="sell").label("side")
    rows = session.execute(
        select(
            Filing,
            Politician,
            side,
            func.min(CongressTxn.txn_date),
            func.count(),
            func.sum(CongressTxn.amount_low),
            func.sum(CongressTxn.amount_high),
            func.count().filter(CongressTxn.amount_high.is_(None)),
        )
        .join(Filing, Filing.id == CongressTxn.filing_id)
        .join(Politician, Politician.id == CongressTxn.politician_id)
        .join(CongressAssetMap, CongressAssetMap.asset_key == CongressTxn.asset_key)
        .where(
            CongressAssetMap.issuer_id == issuer_id,
            CongressAssetMap.status == "mapped",
            CongressTxn.txn_type.in_([*BUY_TYPES, *SELL_TYPES]),
            *current_rows(),
        )
        .group_by(Filing.id, Politician.id, side)
        .order_by(func.min(CongressTxn.txn_date), Filing.id)
    ).all()
    return [
        IssuerCongressEvent(
            filing=f,
            politician=p,
            side=sd,
            first_txn=first,
            rows=n,
            low=int(low),
            high=None if unbounded else int(high or 0),
        )
        for f, p, sd, first, n, low, high, unbounded in rows
    ]
