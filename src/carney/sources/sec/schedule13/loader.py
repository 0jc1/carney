"""Write parsed Schedules 13D and 13G to the database, idempotently by accession (ING-3), and
keep each holder's chain of filings about a company in order (13D-3)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, Issuer, Stake13DG, Stake13DGPerson
from carney.sources.identifiers.cusip import INVALID, MISSING
from carney.sources.identifiers.cusip import normalize as normalize_cusip
from carney.sources.sec.edgar import filing_index_url
from carney.sources.sec.ownership.loader import filer_kind
from carney.sources.sec.schedule13.model import FORMS_13DG, PARSER_VERSION, StakeFiling

SOURCE = "sec"
#: Item 4 is kept up to this many characters.
PURPOSE_MAX = 8000
#: Larger numbers than this are misreads, not stakes (the columns hold 20 digits).
_TOO_BIG = Decimal("1e19")


def chain_key(filing: StakeFiling) -> str:
    return f"{filing.filer_cik or filing.accession}:{filing.issuer_cik}"


def _upsert_issuer(session: Session, f: StakeFiling, filed: date) -> int:
    stmt = insert(Issuer).values(
        cik=f.issuer_cik,
        name=f.issuer_name or f.issuer_cik,
        name_as_of=filed,
        sic=f.issuer_sic,
        sic_description=f.issuer_sic_description,
    )
    newer = stmt.excluded.name_as_of > Issuer.name_as_of
    stmt = stmt.on_conflict_do_update(
        index_elements=[Issuer.cik],
        set_={
            "name": case((newer, stmt.excluded.name), else_=Issuer.name),
            "name_as_of": func.greatest(stmt.excluded.name_as_of, Issuer.name_as_of),
            "sic": func.coalesce(Issuer.sic, stmt.excluded.sic),
            "sic_description": func.coalesce(Issuer.sic_description, stmt.excluded.sic_description),
            "updated_at": func.now(),
        },
    ).returning(Issuer.id)
    return session.execute(stmt).scalar_one()


def _upsert_filer(session: Session, f: StakeFiling, filed: date) -> int | None:
    if not f.filer_cik:
        return None
    name = f.filer_name or f.filer_cik
    stmt = insert(Filer).values(cik=f.filer_cik, name=name, name_as_of=filed, kind=filer_kind(name))
    newer = stmt.excluded.name_as_of > Filer.name_as_of
    stmt = stmt.on_conflict_do_update(
        index_elements=[Filer.cik],
        set_={
            "name": case((newer, stmt.excluded.name), else_=Filer.name),
            "name_as_of": func.greatest(stmt.excluded.name_as_of, Filer.name_as_of),
            "updated_at": func.now(),
        },
    ).returning(Filer.id)
    return session.execute(stmt).scalar_one()


def _number(value: Decimal | None) -> Decimal | None:
    if value is None or abs(value) >= _TOO_BIG:
        return None
    return value


def _percent(value: Decimal | None) -> Decimal | None:
    if value is None or value < 0 or value > 100:
        return None
    return value


def load_stake(
    session: Session, f: StakeFiling, *, raw_document_id: int | None, replace: bool = False
) -> int:
    """Insert a schedule (or, with ``replace``, load it again over the stored one) and reorder
    its chain. Returns the number of reporting persons stored; 0 when already loaded."""
    if f.filed_date is None:
        raise ValueError(f"{f.accession}: filing date unknown")
    existing = session.execute(
        select(Filing.id).where(Filing.source == SOURCE, Filing.accession == f.accession)
    ).scalar_one_or_none()
    if existing is not None and not replace:
        return 0
    issuer_id = _upsert_issuer(session, f, f.filed_date)
    filer_id = _upsert_filer(session, f, f.filed_date)
    values = {
        "source": SOURCE,
        "accession": f.accession,
        "form_type": f.form_type,
        "issuer_id": issuer_id,
        "filed_date": f.filed_date,
        "accepted_at": f.accepted_at,
        # The filing date is the day EDGAR disseminated it (ING-6).
        "public_date": f.filed_date,
        "dataset": "edgar",
        "raw_document_id": raw_document_id,
        "url": filing_index_url(f.filer_cik or f.issuer_cik, f.accession),
        "parser_version": PARSER_VERSION,
        "extra": {"previous_accession": f.previous_accession} if f.previous_accession else {},
    }
    old_key: str | None = None
    if existing is None:
        filing_id = session.execute(insert(Filing).values(values).returning(Filing.id)).scalar_one()
    else:
        filing_id = existing
        session.execute(
            update(Filing).where(Filing.id == filing_id).values(**values, updated_at=func.now())
        )
        old_key = session.execute(
            select(Stake13DG.chain_key).where(Stake13DG.filing_id == filing_id)
        ).scalar_one_or_none()
        session.execute(delete(Stake13DG).where(Stake13DG.filing_id == filing_id))

    cusip = normalize_cusip(f.cusip)
    session.execute(
        insert(Stake13DG).values(
            filing_id=filing_id,
            issuer_id=issuer_id,
            filer_id=filer_id,
            public_date=f.filed_date,
            schedule=f.schedule,
            amendment_no=f.amendment_no,
            cusip=cusip.cusip if cusip.flag not in (INVALID, MISSING) else None,
            class_title=(f.class_title or "")[:500] or None,
            event_date=f.event_date,
            shares=_number(f.shares),
            percent=_percent(f.percent),
            purpose=(f.purpose or "")[:PURPOSE_MAX] or None,
            rule=(f.rule or "")[:32] or None,
            method=f.method,
            confidence=f.confidence,
            chain_key=chain_key(f),
            persons=len(f.persons),
        )
    )
    persons = [
        {
            "filing_id": filing_id,
            "row_no": i,
            "name": p.name,
            "cik": p.cik,
            "sole_voting": _number(p.sole_voting),
            "shared_voting": _number(p.shared_voting),
            "sole_dispositive": _number(p.sole_dispositive),
            "shared_dispositive": _number(p.shared_dispositive),
            "shares": _number(p.shares),
            "percent": _percent(p.percent),
            "types": (p.types or "")[:64] or None,
        }
        for i, p in enumerate(f.persons, start=1)
    ]
    if persons:
        session.execute(insert(Stake13DGPerson), persons)
    relink_chain(session, chain_key(f))
    if old_key is not None and old_key != chain_key(f):
        relink_chain(session, old_key)
    return len(persons)


_SEQUENCE = text(
    """
    WITH ordered AS (
        SELECT s.filing_id,
               row_number() OVER (
                   ORDER BY f.public_date, f.accepted_at NULLS LAST, f.accession
               ) AS seq
        FROM stake_13dg AS s JOIN filing AS f ON f.id = s.filing_id
        WHERE s.chain_key = :key
    )
    UPDATE stake_13dg AS s SET seq = ordered.seq
    FROM ordered
    WHERE s.filing_id = ordered.filing_id AND s.seq IS DISTINCT FROM ordered.seq
    """
)

# An amendment amends the filing it names (XML), else the link before it in the chain. An
# original amends nothing.
_LINK = text(
    """
    WITH chain AS (
        SELECT f.id, f.form_type, s.seq, f.extra ->> 'previous_accession' AS previous
        FROM stake_13dg AS s JOIN filing AS f ON f.id = s.filing_id
        WHERE s.chain_key = :key
    ),
    target AS (
        SELECT c.id,
               CASE WHEN c.form_type LIKE '%/A' THEN coalesce(
                   (SELECT p.id FROM filing AS p
                    WHERE p.source = 'sec' AND p.accession = c.previous
                      AND p.form_type = ANY(:forms)),
                   (SELECT b.id FROM chain AS b WHERE b.seq = c.seq - 1)
               ) END AS amends
        FROM chain AS c
    )
    UPDATE filing AS f SET amends_filing_id = target.amends
    FROM target
    WHERE f.id = target.id AND f.amends_filing_id IS DISTINCT FROM target.amends
    """
)


def relink_chain(session: Session, key: str) -> None:
    """Number a chain's filings in public order and point each amendment at what it amends."""
    session.execute(_SEQUENCE, {"key": key})
    session.execute(_LINK, {"key": key, "forms": sorted(FORMS_13DG)})
