"""Write parsed Form 144 notices to the database, idempotently by accession (ING-3), link
amendments to their originals (ING-8) and match the company's notices to Form 4 sales again
(144-2)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, Issuer, Notice144
from carney.sources.sec.edgar import filing_index_url
from carney.sources.sec.form144.matching import WINDOW_BEFORE, WINDOW_DAYS, match_issuers
from carney.sources.sec.form144.model import FORMS_144, PARSER_VERSION
from carney.sources.sec.form144.model import Notice144 as ParsedNotice
from carney.sources.sec.ownership.loader import filer_kind

SOURCE = "sec"


def _upsert_issuer(session: Session, n: ParsedNotice, filed: date) -> int:
    stmt = insert(Issuer).values(
        cik=n.issuer_cik,
        name=n.issuer_name or n.issuer_cik,
        name_as_of=filed,
        sic=n.issuer_sic,
        sic_description=n.issuer_sic_description,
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


def _upsert_seller(session: Session, n: ParsedNotice, filed: date) -> int | None:
    if not n.seller_cik:
        return None
    name = n.seller_filer_name or n.seller_name or n.seller_cik
    stmt = insert(Filer).values(
        cik=n.seller_cik, name=name, name_as_of=filed, kind=filer_kind(name)
    )
    # Form 4 headers name filers too: keep the newest name, as they do.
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


def load_notice(
    session: Session, n: ParsedNotice, *, raw_document_id: int | None, replace: bool = False
) -> int:
    """Insert a notice (or, with ``replace``, load it again over the stored one), link
    amendments and match the company's notices to sales. Returns 1 when stored, 0 when already
    loaded."""
    if n.filed_date is None:
        raise ValueError(f"{n.accession}: filing date unknown")
    existing = session.execute(
        select(Filing.id).where(Filing.source == SOURCE, Filing.accession == n.accession)
    ).scalar_one_or_none()
    if existing is not None and not replace:
        return 0
    issuer_id = _upsert_issuer(session, n, n.filed_date)
    seller_id = _upsert_seller(session, n, n.filed_date)
    values = {
        "source": SOURCE,
        "accession": n.accession,
        "form_type": n.form_type,
        "issuer_id": issuer_id,
        "filed_date": n.filed_date,
        "accepted_at": n.accepted_at,
        # The filing date is the day EDGAR disseminated it (ING-6).
        "public_date": n.filed_date,
        "dataset": "edgar",
        "raw_document_id": raw_document_id,
        "url": filing_index_url(n.seller_cik or n.issuer_cik, n.accession),
        "parser_version": PARSER_VERSION,
        "extra": {"previous_accession": n.previous_accession} if n.previous_accession else {},
    }
    if existing is None:
        filing_id = session.execute(insert(Filing).values(values).returning(Filing.id)).scalar_one()
    else:
        filing_id = existing
        session.execute(
            update(Filing).where(Filing.id == filing_id).values(**values, updated_at=func.now())
        )
        session.execute(delete(Notice144).where(Notice144.filing_id == filing_id))
    first = n.lines[0] if n.lines else None
    anchor = n.approx_sale_date or n.filed_date
    session.execute(
        insert(Notice144).values(
            filing_id=filing_id,
            issuer_id=issuer_id,
            seller_filer_id=seller_id,
            seller_name=n.seller_name,
            relationships=n.relationships,
            public_date=n.filed_date,
            class_title=first.class_title if first else None,
            shares=n.shares,
            value=n.value,
            approx_sale_date=n.approx_sale_date,
            broker=first.broker if first else None,
            exchange=first.exchange if first else None,
            lines=[
                {
                    "class": line.class_title,
                    "broker": line.broker,
                    "shares": None if line.shares is None else str(line.shares),
                    "value": None if line.value is None else str(line.value),
                    "outstanding": None if line.outstanding is None else str(line.outstanding),
                    "date": line.approx_sale_date.isoformat() if line.approx_sale_date else None,
                    "exchange": line.exchange,
                }
                for line in n.lines
            ],
            sold_past_3_months=n.sold_past_3_months,
            plan_adoption_date=max(n.plan_adoption_dates) if n.plan_adoption_dates else None,
            notice_date=n.notice_date,
            window_start=min(anchor, n.filed_date) - WINDOW_BEFORE,
            window_end=max(anchor, n.filed_date) + WINDOW_DAYS,
        )
    )
    link_amendments(session, issuer_id)
    match_issuers(session, [issuer_id])
    return 1


# An amendment corrects the notice it names, else the seller's latest earlier notice about the
# company; the original then reads as superseded by the latest amendment.
_LINK = text(
    """
    UPDATE filing AS a
    SET amends_filing_id = coalesce(
        (SELECT o.id FROM filing AS o
         WHERE o.source = 'sec' AND o.accession = a.extra ->> 'previous_accession'
           AND o.form_type = ANY(:forms)),
        (SELECT o.id FROM filing AS o
         JOIN notice_144 AS no ON no.filing_id = o.id
         JOIN notice_144 AS na ON na.filing_id = a.id
         WHERE o.issuer_id = a.issuer_id AND o.form_type = '144'
           AND o.filed_date <= a.filed_date
           AND no.seller_filer_id IS NOT DISTINCT FROM na.seller_filer_id
         ORDER BY o.filed_date DESC, o.accession DESC LIMIT 1)
    )
    WHERE a.source = 'sec' AND a.form_type = '144/A' AND a.issuer_id = :issuer
      AND a.amends_filing_id IS NULL
    """
)

_SUPERSEDE = text(
    """
    WITH latest AS (
        SELECT DISTINCT ON (amends_filing_id) amends_filing_id AS original_id, id AS latest_id
        FROM filing
        WHERE amends_filing_id IS NOT NULL AND issuer_id = :issuer AND form_type = ANY(:forms)
        ORDER BY amends_filing_id, filed_date DESC, accepted_at DESC NULLS LAST, accession DESC
    )
    UPDATE filing AS f
    SET superseded_by_id = latest.latest_id
    FROM latest
    WHERE (f.id = latest.original_id
           OR (f.amends_filing_id = latest.original_id AND f.id <> latest.latest_id))
      AND f.superseded_by_id IS DISTINCT FROM latest.latest_id
    """
)


def link_amendments(session: Session, issuer_id: int) -> None:
    params = {"issuer": issuer_id, "forms": sorted(FORMS_144)}
    session.execute(_LINK, params)
    session.execute(_SUPERSEDE, params)
