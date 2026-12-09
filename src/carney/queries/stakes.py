"""5% holders from Schedules 13D and 13G (13D-3, UI-1, UI-2, UI-6, UI-7).

A stake row is one filing: the holder's (FILED BY filer's) stake in a company as of that
filing, with the filing before it in the same chain for comparison. "Latest" rows are the last
filing of each chain: the holder's current position as far as filings tell.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from carney.db.models import Filer, Filing, Issuer, Stake13DG, Stake13DGPerson

StakeSort = Literal["public_date", "percent", "change"]
#: new: a holder's first filing about a company; activist: a first 13D, or a 13D after 13Gs
#: (the holder may now seek to influence control); all: every filing.
StakeKind = Literal["all", "new", "activist"]


@dataclass
class StakeFilter:
    filing_id: int | None = None
    issuer_id: int | None = None
    filer_id: int | None = None
    chain_key: str | None = None
    schedule: Literal["13D", "13G"] | None = None
    kind: StakeKind = "all"
    #: Only each chain's latest filing.
    latest: bool = False
    min_percent: float | None = None
    #: Only stakes read with this confidence (high excludes best-effort legacy reads).
    confidence: Literal["high", "low", "none"] | None = None
    since: date | None = None
    until: date | None = None


@dataclass
class StakeRow:
    stake: Stake13DG
    filing: Filing
    issuer: Issuer
    filer: Filer | None
    prev_percent: Decimal | None
    prev_shares: Decimal | None
    prev_schedule: str | None
    prev_date: date | None
    #: Filings in the chain.
    chain_length: int
    #: The first reporting person's name: who the filer reports for when there is no FILED BY.
    lead_person: str | None


def _previous() -> Any:
    return aliased(Stake13DG, name="prev")


def stakes_query(f: StakeFilter) -> tuple[Select, Any]:
    s = Stake13DG
    prev = _previous()
    same_chain = aliased(Stake13DG, name="same_chain")
    chain_length = (
        select(func.max(same_chain.seq))
        .where(same_chain.chain_key == s.chain_key)
        .correlate(s)
        .scalar_subquery()
    )
    lead = (
        select(Stake13DGPerson.name)
        .where(Stake13DGPerson.filing_id == s.filing_id)
        .order_by(Stake13DGPerson.row_no)
        .limit(1)
        .correlate(s)
        .scalar_subquery()
    )
    stmt = (
        select(
            s,
            Filing,
            Issuer,
            Filer,
            prev.percent,
            prev.shares,
            prev.schedule,
            prev.public_date,
            chain_length.label("chain_length"),
            lead.label("lead_person"),
        )
        .join(Filing, Filing.id == s.filing_id)
        .join(Issuer, Issuer.id == s.issuer_id)
        .outerjoin(Filer, Filer.id == s.filer_id)
        .outerjoin(prev, and_(prev.chain_key == s.chain_key, prev.seq == s.seq - 1))
    )
    if f.filing_id is not None:
        stmt = stmt.where(s.filing_id == f.filing_id)
    if f.issuer_id is not None:
        stmt = stmt.where(s.issuer_id == f.issuer_id)
    if f.filer_id is not None:
        stmt = stmt.where(s.filer_id == f.filer_id)
    if f.chain_key is not None:
        stmt = stmt.where(s.chain_key == f.chain_key)
    if f.schedule is not None:
        stmt = stmt.where(s.schedule == f.schedule)
    # A chain's first loaded filing is new only if it is an original: an amendment first means
    # the filings before it are not loaded (before coverage starts).
    first = and_(s.seq == 1, Filing.form_type.not_like("%/A"))
    if f.kind == "new":
        stmt = stmt.where(first)
    elif f.kind == "activist":
        stmt = stmt.where(s.schedule == "13D", or_(first, prev.schedule == "13G"))
    if f.latest:
        later = aliased(Stake13DG, name="later")
        stmt = stmt.where(~exists().where(later.chain_key == s.chain_key, later.seq > s.seq))
    if f.min_percent is not None:
        stmt = stmt.where(s.percent >= f.min_percent)
    if f.confidence is not None:
        stmt = stmt.where(s.confidence == f.confidence)
    if f.since is not None:
        stmt = stmt.where(s.public_date >= f.since)
    if f.until is not None:
        stmt = stmt.where(s.public_date <= f.until)
    return stmt, prev


def stakes(
    session: Session,
    *,
    filters: StakeFilter,
    sort: StakeSort = "public_date",
    order: Literal["asc", "desc"] = "desc",
    offset: int = 0,
    limit: int = 50,
    count: bool = True,
) -> tuple[list[StakeRow], int | None]:
    stmt, prev = stakes_query(filters)
    s = Stake13DG
    key: Any
    if sort == "percent":
        key = s.percent
    elif sort == "change":
        key = s.percent - func.coalesce(prev.percent, 0)
    else:
        key = s.public_date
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
    return [StakeRow(*row) for row in rows], total


def chain_history(session: Session, chain_key: str) -> list[StakeRow]:
    rows, _ = stakes(
        session,
        filters=StakeFilter(chain_key=chain_key),
        order="asc",
        limit=1000,
        count=False,
    )
    return rows


def persons(session: Session, filing_id: int) -> list[Stake13DGPerson]:
    return list(
        session.scalars(
            select(Stake13DGPerson)
            .where(Stake13DGPerson.filing_id == filing_id)
            .order_by(Stake13DGPerson.row_no)
        )
    )


@dataclass
class HolderSummary:
    filer: Filer
    filings: int
    companies: int
    activist: int
    first_public: date | None
    last_public: date | None


def holder_summary(session: Session, filer_id: int) -> HolderSummary | None:
    filer = session.get(Filer, filer_id)
    if filer is None:
        return None
    s = Stake13DG
    filings, companies, activist, first, last = session.execute(
        select(
            func.count(),
            func.count(func.distinct(s.issuer_id)),
            func.count().filter(s.schedule == "13D"),
            func.min(s.public_date),
            func.max(s.public_date),
        ).where(s.filer_id == filer_id)
    ).one()
    return HolderSummary(filer, filings, companies, activist, first, last)


@dataclass
class StakeEvent:
    filing: Filing
    stake: Stake13DG
    holder: str
    holder_cik: str | None
    prev_percent: Decimal | None


def issuer_stake_events(session: Session, issuer_id: int) -> list[StakeEvent]:
    """The company's 13D and 13G filings, for the chart (UI-2)."""
    rows, _ = stakes(
        session,
        filters=StakeFilter(issuer_id=issuer_id),
        order="asc",
        limit=2000,
        count=False,
    )
    return [
        StakeEvent(
            filing=r.filing,
            stake=r.stake,
            holder=r.filer.name if r.filer else (r.lead_person or "Unknown holder"),
            holder_cik=r.filer.cik if r.filer else None,
            prev_percent=r.prev_percent,
        )
        for r in rows
    ]
