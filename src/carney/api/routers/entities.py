"""Search (UI-1) and the company and insider pages (UI-2, UI-3). Entities are addressed by CIK,
which stays stable across rebuilds of the database (ID-3)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from carney.api.deps import DbSession
from carney.api.schemas import FilerRef, IssuerRef, Roles, filer_sec_url, issuer_sec_url
from carney.queries import entities, funds, search
from carney.sources.sec.edgar import EASTERN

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


class SearchResults(BaseModel):
    query: str
    issuers: list[IssuerHit]
    filers: list[FilerHit]


@router.get("/search", response_model=SearchResults)
def search_entities(
    db: DbSession,
    q: Annotated[str, Query(min_length=1, max_length=100, description="Name, ticker or CIK")],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SearchResults:
    """Companies and insiders by name (every word, any order), ticker or CIK."""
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
    return SearchResults(query=q, issuers=issuers, filers=filers)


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
