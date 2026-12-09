"""Global search over companies, insiders, 13F managers, 5% holders and members of Congress by
name, ticker or CIK (UI-1, NF-P2).

Names match when every word of the query appears in them, in any order: SEC filer names are
"LAST FIRST MIDDLE", so "tim cook" finds "COOK TIMOTHY D". The trigram indexes on both name
columns serve these ``ILIKE`` matches. Exact CIK and ticker matches rank first, then names by
trigram similarity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from sqlalchemy import and_, case, exists, func, or_, select, true
from sqlalchemy.orm import Session

from carney.db.models import (
    CongressDocument,
    Filer,
    Filing,
    FilingOwner,
    Issuer,
    IssuerTicker,
    ManagerQuarter13F,
    Politician,
    Stake13DG,
)
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS

Match = Literal["cik", "ticker", "former_ticker", "name"]
MAX_WORDS = 8


@dataclass
class IssuerHit:
    issuer: Issuer
    match: Match
    last_public_date: date | None


@dataclass
class FilerHit:
    filer: Filer
    match: Match
    last_public_date: date | None
    #: Their most recent insider filing: the company and their roles there.
    latest_issuer: Issuer | None
    latest_owner: FilingOwner | None


def _words(query: str) -> list[str]:
    return query.split()[:MAX_WORDS]


def _cik(query: str) -> str | None:
    digits = query.strip()
    return digits.zfill(10) if digits.isdigit() and len(digits) <= 10 else None


def _name_matches(column: Any, query: str) -> Any:
    return and_(*(column.icontains(word, autoescape=True) for word in _words(query)))


def search_issuers(session: Session, query: str, *, limit: int = 10) -> list[IssuerHit]:
    query = query.strip()
    if not query:
        return []
    ticker = query.upper()
    cik = _cik(query)
    former = Issuer.id.in_(select(IssuerTicker.issuer_id).where(IssuerTicker.ticker == ticker))
    whens: list[tuple[Any, int]] = [(Issuer.cik == cik, 0)] if cik else []
    whens += [
        (Issuer.ticker == ticker, 1),
        (former, 2),
        (func.upper(Issuer.name) == ticker, 3),
        (Issuer.name.istartswith(query, autoescape=True), 4),
    ]
    rank = case(*whens, else_=5)
    last_public = (
        select(func.max(Filing.public_date))
        .where(
            Filing.issuer_id == Issuer.id,
            Filing.superseded_by_id.is_(None),
            Filing.form_type.in_(sorted(OWNERSHIP_FORMS)),
        )
        .scalar_subquery()
    )
    conditions = [_name_matches(Issuer.name, query), Issuer.ticker == ticker, former]
    if cik:
        conditions.append(Issuer.cik == cik)
    stmt = (
        select(Issuer, rank.label("rank"), last_public.label("last_public_date"))
        .where(or_(*conditions))
        .order_by(rank, func.similarity(Issuer.name, query).desc(), Issuer.name, Issuer.id)
        .limit(limit)
    )
    matches: dict[int, Match] = {0: "cik", 1: "ticker", 2: "former_ticker"}
    return [
        IssuerHit(issuer, matches.get(rank_value, "name"), last)
        for issuer, rank_value, last in session.execute(stmt).all()
    ]


def search_filers(session: Session, query: str, *, limit: int = 10) -> list[FilerHit]:
    query = query.strip()
    if not query:
        return []
    cik = _cik(query)
    whens: list[tuple[Any, int]] = [(Filer.cik == cik, 0)] if cik else []
    whens += [
        (func.upper(Filer.name) == query.upper(), 1),
        (Filer.name.istartswith(query, autoescape=True), 2),
    ]
    rank = case(*whens, else_=3)
    latest = (
        select(
            FilingOwner.filing_id.label("filing_id"),
            Filing.issuer_id.label("issuer_id"),
            Filing.public_date.label("public_date"),
        )
        .join(Filing, Filing.id == FilingOwner.filing_id)
        .where(
            FilingOwner.filer_id == Filer.id,
            Filing.superseded_by_id.is_(None),
            Filing.issuer_id.is_not(None),
        )
        .order_by(Filing.public_date.desc(), Filing.id.desc())
        .limit(1)
        .lateral("latest")
    )
    conditions = [_name_matches(Filer.name, query)]
    if cik:
        conditions.append(Filer.cik == cik)
    # Only insiders: 13F managers are filers too, and are searched separately.
    is_insider = exists().where(FilingOwner.filer_id == Filer.id)
    stmt = (
        select(
            Filer, rank.label("rank"), latest.c.filing_id, latest.c.issuer_id, latest.c.public_date
        )
        .outerjoin(latest, true())
        .where(or_(*conditions), is_insider)
        .order_by(rank, func.similarity(Filer.name, query).desc(), Filer.name, Filer.id)
        .limit(limit)
    )
    rows = session.execute(stmt).all()
    issuers = {
        issuer.id: issuer
        for issuer in session.scalars(
            select(Issuer).where(Issuer.id.in_({row.issuer_id for row in rows if row.issuer_id}))
        )
    }
    owners = {
        (owner.filing_id, owner.filer_id): owner
        for owner in session.scalars(
            select(FilingOwner).where(
                FilingOwner.filing_id.in_({row.filing_id for row in rows if row.filing_id})
            )
        )
    }
    return [
        FilerHit(
            filer,
            "cik" if rank_value == 0 else "name",
            public_date,
            issuers.get(issuer_id) if issuer_id else None,
            owners.get((filing_id, filer.id)) if filing_id else None,
        )
        for filer, rank_value, filing_id, issuer_id, public_date in rows
    ]


@dataclass
class ManagerHit:
    filer: Filer
    match: Match
    #: Its latest summarized quarter.
    latest: ManagerQuarter13F | None


def search_managers(session: Session, query: str, *, limit: int = 10) -> list[ManagerHit]:
    """13F managers (filers with a summarized quarter) by name or CIK; larger ones first among
    equally good name matches."""
    query = query.strip()
    if not query:
        return []
    cik = _cik(query)
    whens: list[tuple[Any, int]] = [(Filer.cik == cik, 0)] if cik else []
    whens += [
        (func.upper(Filer.name) == query.upper(), 1),
        (Filer.name.istartswith(query, autoescape=True), 2),
    ]
    rank = case(*whens, else_=3)
    conditions = [_name_matches(Filer.name, query)]
    if cik:
        conditions.append(Filer.cik == cik)
    summary = ManagerQuarter13F
    latest = (
        select(func.max(ManagerQuarter13F.quarter))
        .where(ManagerQuarter13F.manager_id == Filer.id)
        .correlate(Filer)
        .scalar_subquery()
    )
    stmt = (
        select(Filer, rank.label("rank"), summary)
        .select_from(Filer)
        .join(summary, and_(summary.manager_id == Filer.id, summary.quarter == latest))
        .where(or_(*conditions))
        .order_by(
            rank,
            summary.long_value.desc(),
            func.similarity(Filer.name, query).desc(),
            Filer.id,
        )
        .limit(limit)
    )
    return [
        ManagerHit(filer, "cik" if rank_value == 0 else "name", quarter)
        for filer, rank_value, quarter in session.execute(stmt).all()
    ]


@dataclass
class HolderHit:
    filer: Filer
    match: Match
    #: Companies they filed a 13D or 13G about, and their latest such filing's date.
    companies: int
    last_public_date: date | None


def search_holders(session: Session, query: str, *, limit: int = 10) -> list[HolderHit]:
    """5% holders (filers of Schedules 13D and 13G) by name or CIK; those reporting on more
    companies first among equally good name matches."""
    query = query.strip()
    if not query:
        return []
    cik = _cik(query)
    whens: list[tuple[Any, int]] = [(Filer.cik == cik, 0)] if cik else []
    whens += [
        (func.upper(Filer.name) == query.upper(), 1),
        (Filer.name.istartswith(query, autoescape=True), 2),
    ]
    rank = case(*whens, else_=3)
    conditions = [_name_matches(Filer.name, query)]
    if cik:
        conditions.append(Filer.cik == cik)
    stats = (
        select(
            Stake13DG.filer_id.label("filer_id"),
            func.count(func.distinct(Stake13DG.issuer_id)).label("companies"),
            func.max(Stake13DG.public_date).label("last_public"),
        )
        .where(Stake13DG.filer_id.is_not(None))
        .group_by(Stake13DG.filer_id)
        .subquery()
    )
    stmt = (
        select(Filer, rank.label("rank"), stats.c.companies, stats.c.last_public)
        .join(stats, stats.c.filer_id == Filer.id)
        .where(or_(*conditions))
        .order_by(
            rank,
            stats.c.companies.desc(),
            func.similarity(Filer.name, query).desc(),
            Filer.id,
        )
        .limit(limit)
    )
    return [
        HolderHit(filer, "cik" if rank_value == 0 else "name", companies, last_public)
        for filer, rank_value, companies, last_public in session.execute(stmt).all()
    ]


@dataclass
class MemberHit:
    politician: Politician
    #: PTRs filed, and the latest one's filing date.
    reports: int
    last_filed: date | None


_SEAT = re.compile(r"^([A-Za-z]{2})[- ]?(\d{1,2})$")


def search_politicians(session: Session, query: str, *, limit: int = 10) -> list[MemberHit]:
    """Members of Congress by name (every word, in any order, nickname included), Bioguide ID or
    House seat ("MO-4", "MO04"); serving members first, then those who filed most."""
    query = query.strip()
    if not query:
        return []
    names = func.concat_ws(" ", Politician.full_name, Politician.nickname)
    conditions = [_name_matches(names, query), Politician.bioguide_id == query.upper()]
    seat = _SEAT.match(query)
    if seat:
        conditions.append(
            and_(
                Politician.state == seat.group(1).upper(),
                Politician.district == int(seat.group(2)),
            )
        )
    reports = (
        select(func.count(), func.max(Filing.filed_date))
        .select_from(CongressDocument)
        .join(Filing, Filing.id == CongressDocument.filing_id)
        .where(CongressDocument.politician_id == Politician.id)
        .lateral("reports")
    )
    count, last = reports.c
    stmt = (
        select(Politician, count, last)
        .outerjoin(reports, true())
        .where(or_(*conditions), Politician.merged_into_id.is_(None))
        .order_by(
            (Politician.bioguide_id == query.upper()).desc(),
            Politician.current.desc(),
            func.similarity(Politician.full_name, query).desc(),
            count.desc(),
            Politician.last_name,
            Politician.id,
        )
        .limit(limit)
    )
    return [MemberHit(p, n or 0, f) for p, n, f in session.execute(stmt).all()]
