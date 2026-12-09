"""Write parsed ownership filings to the database, idempotently (ING-3).

Filings are keyed by accession number. A filing already loaded is skipped, except that a
per-filing EDGAR document replaces a row loaded from a bulk data set (it carries the acceptance
time and the issuer's SIC code). Replacement updates the filing in place, so its id is stable.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, FilingOwner, InsiderTxn, Issuer, IssuerTicker
from carney.sources.sec.edgar import EASTERN, filing_index_url
from carney.sources.sec.form144.matching import match_issuers
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS, PARSER_VERSION, OwnershipFiling

SOURCE = "sec"
#: Higher wins when the same accession arrives through two ingestion paths.
_DATASET_RANK = {"sec-form345": 1, "edgar": 2}

_ENTITY_RE = re.compile(
    r"\b(L\.?L\.?C|L\.?L\.?L\.?P|L\.?L\.?P|L\.?P|INC|INCORPORATED|CORP|CORPORATION|COMPANY|CO"
    r"|FUNDS?|TRUST|CAPITAL|PARTNERS|PARTNERSHIP|HOLDINGS?|MANAGEMENT|ADVIS[OE]RS?|LTD|LIMITED"
    r"|GROUP|BANK|PLC|ASSOCIATES|FOUNDATION|VENTURES|INVESTMENTS?|S\.?A|N\.?V|GMBH|AG|ULC"
    r"|SPV|OFFSHORE|ONSHORE|MASTER|ENDOWMENT|PENSION|SECURITIES|FINANCIAL|ESTATE)\b",
    re.IGNORECASE,
)


def filer_kind(name: str) -> str:
    """Heuristic: names with a corporate or fund word are entities, everything else a person."""
    return "entity" if _ENTITY_RE.search(name) else "person"


@dataclass
class LoadResult:
    inserted: int = 0
    replaced: int = 0
    skipped: int = 0
    rows: int = 0
    filing_ids: dict[str, int] = field(default_factory=dict)

    def merge(self, other: LoadResult) -> None:
        self.inserted += other.inserted
        self.replaced += other.replaced
        self.skipped += other.skipped
        self.rows += other.rows
        self.filing_ids.update(other.filing_ids)


def _upsert_issuers(session: Session, filings: Sequence[OwnershipFiling]) -> dict[str, int]:
    latest: dict[str, dict[str, Any]] = {}
    for f in filings:
        as_of = f.filed_date or date.min
        current = latest.get(f.issuer_cik)
        if current is None or as_of >= current["name_as_of"]:
            latest[f.issuer_cik] = {
                "cik": f.issuer_cik,
                "name": f.issuer_name or (current or {}).get("name") or f.issuer_cik,
                "name_as_of": as_of,
                "sic": f.issuer_sic or (current or {}).get("sic"),
                "sic_description": f.issuer_sic_description
                or (current or {}).get("sic_description"),
            }
    if not latest:
        return {}
    # Sorted, so concurrent loads lock rows in the same order (no deadlocks).
    stmt = insert(Issuer).values([latest[cik] for cik in sorted(latest)])
    newer = stmt.excluded.name_as_of >= Issuer.name_as_of
    stmt = stmt.on_conflict_do_update(
        index_elements=[Issuer.cik],
        set_={
            "name": case((newer, stmt.excluded.name), else_=Issuer.name),
            "name_as_of": func.greatest(stmt.excluded.name_as_of, Issuer.name_as_of),
            "sic": func.coalesce(stmt.excluded.sic, Issuer.sic),
            "sic_description": func.coalesce(stmt.excluded.sic_description, Issuer.sic_description),
            "updated_at": func.now(),
        },
    ).returning(Issuer.cik, Issuer.id)
    return dict(session.execute(stmt).all())


def _upsert_filers(session: Session, filings: Sequence[OwnershipFiling]) -> dict[str, int]:
    latest: dict[str, dict[str, Any]] = {}
    for f in filings:
        as_of = f.filed_date or date.min
        for owner in f.owners:
            current = latest.get(owner.cik)
            if current is None or as_of >= current["name_as_of"]:
                name = owner.name or (current or {}).get("name") or owner.cik
                latest[owner.cik] = {
                    "cik": owner.cik,
                    "name": name,
                    "name_as_of": as_of,
                    "kind": filer_kind(name),
                }
    if not latest:
        return {}
    stmt = insert(Filer).values([latest[cik] for cik in sorted(latest)])
    newer = stmt.excluded.name_as_of >= Filer.name_as_of
    stmt = stmt.on_conflict_do_update(
        index_elements=[Filer.cik],
        set_={
            "name": case((newer, stmt.excluded.name), else_=Filer.name),
            "kind": case((newer, stmt.excluded.kind), else_=Filer.kind),
            "name_as_of": func.greatest(stmt.excluded.name_as_of, Filer.name_as_of),
            "updated_at": func.now(),
        },
    ).returning(Filer.cik, Filer.id)
    return dict(session.execute(stmt).all())


def _filing_values(f: OwnershipFiling, issuer_id: int, raw_document_id: int | None) -> dict:
    if f.filed_date is None:
        raise ValueError(f"{f.accession}: filing date unknown")
    return {
        "source": SOURCE,
        "accession": f.accession,
        "form_type": f.form_type,
        "issuer_id": issuer_id,
        "period_of_report": f.period_of_report,
        "filed_date": f.filed_date,
        "accepted_at": f.accepted_at,
        # EDGAR's filing date is the day the filing was disseminated (Section 16 filings accepted
        # until 10 p.m. ET keep that day's date), so it is the public date (ING-6).
        "public_date": f.filed_date,
        "date_of_orig_sub": f.date_of_orig_sub,
        "dataset": f.dataset,
        "raw_document_id": raw_document_id,
        "url": filing_index_url(f.issuer_cik, f.accession),
        "parser_version": PARSER_VERSION,
        "extra": {
            "remarks": f.remarks,
            "aff10b5one": f.aff10b5one,
            "not_subject_to_section16": f.not_subject_to_section16,
            "no_securities_owned": f.no_securities_owned,
            "schema_version": f.schema_version,
            "footnotes": f.footnotes,
        },
    }


def public_time(accepted_at: datetime | None, public_date: date) -> datetime:
    """When a filing became public: its acceptance time, else the start of its public date."""
    return accepted_at or datetime.combine(public_date, time(), tzinfo=EASTERN)


def _row_values(f: OwnershipFiling, filing_id: int, issuer_id: int) -> list[dict]:
    rows = []
    for r in f.rows:
        rows.append(
            {
                "filing_id": filing_id,
                "issuer_id": issuer_id,
                "public_date": f.filed_date,
                "public_at": public_time(f.accepted_at, f.filed_date),
                "seq": r.seq,
                "is_derivative": r.is_derivative,
                "is_holding": r.is_holding,
                "security_title": r.security_title,
                "txn_date": r.txn_date,
                "deemed_execution_date": r.deemed_execution_date,
                "txn_form_type": r.txn_form_type,
                "txn_code": r.txn_code,
                "equity_swap": r.equity_swap,
                "timeliness": r.timeliness,
                "shares": r.shares,
                "price": r.price,
                "acquired_disposed": r.acquired_disposed,
                "value": r.value,
                "shares_owned_after": r.shares_owned_after,
                "value_owned_after": r.value_owned_after,
                "direct_indirect": r.direct_indirect,
                "nature_of_ownership": r.nature_of_ownership,
                "conversion_price": r.conversion_price,
                "exercise_date": r.exercise_date,
                "expiration_date": r.expiration_date,
                "underlying_title": r.underlying_title,
                "underlying_shares": r.underlying_shares,
                "footnote_ids": r.footnote_ids,
                "trade_type": r.trade_type,
                "is_10b5_1": r.is_10b5_1,
                "plan_basis": r.plan_basis,
                "flags": r.flags,
            }
        )
    return rows


def load_filings(
    session: Session,
    filings: Iterable[OwnershipFiling],
    *,
    raw_document_ids: dict[str, int] | None = None,
    replace: bool = False,
) -> LoadResult:
    """Insert (or upgrade) a batch of filings with their owners and rows. Does not commit.

    With ``replace``, filings already loaded from an equally good source are replaced too (used
    to re-derive rows after a parser upgrade); a data set row still never replaces XML.
    """
    raw_document_ids = raw_document_ids or {}
    batch: dict[str, OwnershipFiling] = {}
    for f in filings:
        batch[f.accession] = f
    result = LoadResult()
    if not batch:
        return result

    existing = {
        acc: (id_, dataset)
        for acc, id_, dataset in session.execute(
            select(Filing.accession, Filing.id, Filing.dataset).where(
                Filing.source == SOURCE, Filing.accession.in_(list(batch))
            )
        )
    }
    to_insert: list[OwnershipFiling] = []
    to_replace: list[tuple[int, OwnershipFiling]] = []
    for acc, f in batch.items():
        if acc not in existing:
            to_insert.append(f)
            continue
        existing_id, existing_dataset = existing[acc]
        result.filing_ids[acc] = existing_id
        new_rank = _DATASET_RANK.get(f.dataset, 0)
        old_rank = _DATASET_RANK.get(existing_dataset, 0)
        if new_rank > old_rank or (replace and new_rank == old_rank):
            to_replace.append((existing_id, f))
        else:
            result.skipped += 1
    work = to_insert + [f for _, f in to_replace]
    if not work:
        return result

    issuer_ids = _upsert_issuers(session, work)
    filer_ids = _upsert_filers(session, work)

    filing_ids: dict[str, int] = {}
    if to_insert:
        values = [
            _filing_values(f, issuer_ids[f.issuer_cik], raw_document_ids.get(f.accession))
            for f in to_insert
        ]
        for acc, id_ in session.execute(
            insert(Filing).returning(Filing.accession, Filing.id), values
        ):
            filing_ids[acc] = id_
        result.inserted += len(to_insert)
    for existing_id, f in to_replace:
        values = _filing_values(f, issuer_ids[f.issuer_cik], raw_document_ids.get(f.accession))
        session.execute(
            update(Filing).where(Filing.id == existing_id).values(**values, updated_at=func.now())
        )
        filing_ids[f.accession] = existing_id
        result.replaced += 1
    if to_replace:
        replaced_ids = [id_ for id_, _ in to_replace]
        session.execute(delete(FilingOwner).where(FilingOwner.filing_id.in_(replaced_ids)))
        session.execute(delete(InsiderTxn).where(InsiderTxn.filing_id.in_(replaced_ids)))
    result.filing_ids.update(filing_ids)

    owner_rows: list[dict] = []
    txn_rows: list[dict] = []
    tickers: dict[tuple[int, str], tuple[date, date]] = {}
    for f in work:
        filing_id = filing_ids[f.accession]
        issuer_id = issuer_ids[f.issuer_cik]
        seen_owners: set[int] = set()
        for o in f.owners:
            filer_id = filer_ids[o.cik]
            if filer_id in seen_owners:
                continue
            seen_owners.add(filer_id)
            owner_rows.append(
                {
                    "filing_id": filing_id,
                    "filer_id": filer_id,
                    "is_director": o.is_director,
                    "is_officer": o.is_officer,
                    "is_ten_percent_owner": o.is_ten_percent_owner,
                    "is_other": o.is_other,
                    "officer_title": o.officer_title,
                    "other_text": o.other_text,
                }
            )
        txn_rows.extend(_row_values(f, filing_id, issuer_id))
        if f.issuer_ticker and f.filed_date:
            key = (issuer_id, f.issuer_ticker[:16])
            first, last = tickers.get(key, (f.filed_date, f.filed_date))
            tickers[key] = (min(first, f.filed_date), max(last, f.filed_date))
    if owner_rows:
        session.execute(insert(FilingOwner), owner_rows)
    if txn_rows:
        session.execute(insert(InsiderTxn), txn_rows)
        result.rows += len(txn_rows)
    if tickers:
        _record_tickers(session, tickers)
    affected_issuers = sorted({issuer_ids[f.issuer_cik] for f in work})
    refresh_issuer_tickers(session, affected_issuers)
    link_amendments(session, affected_issuers)
    # Sales may follow a Form 144 notice of these companies (144-2).
    match_issuers(session, affected_issuers)
    return result


def _record_tickers(session: Session, tickers: dict[tuple[int, str], tuple[date, date]]) -> None:
    stmt = insert(IssuerTicker).values(
        [
            {
                "issuer_id": issuer_id,
                "ticker": ticker,
                "source": "form345",
                "first_seen": first,
                "last_seen": last,
            }
            for (issuer_id, ticker), (first, last) in sorted(tickers.items())
        ]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[IssuerTicker.issuer_id, IssuerTicker.ticker, IssuerTicker.source],
        set_={
            "first_seen": func.least(IssuerTicker.first_seen, stmt.excluded.first_seen),
            "last_seen": func.greatest(IssuerTicker.last_seen, stmt.excluded.last_seen),
        },
    )
    session.execute(stmt)


_REFRESH_TICKERS = text(
    """
    UPDATE issuer AS i
    SET ticker = latest.ticker
    FROM (
        SELECT DISTINCT ON (issuer_id) issuer_id, ticker
        FROM issuer_ticker
        WHERE issuer_id = ANY(:ids)
        ORDER BY issuer_id, (source = 'manual') DESC, last_seen DESC,
                 (source = 'company_tickers') DESC, ticker
    ) AS latest
    WHERE i.id = latest.issuer_id AND i.ticker IS DISTINCT FROM latest.ticker
    """
)


def refresh_issuer_tickers(session: Session, issuer_ids: Sequence[int]) -> None:
    """Set each issuer's current ticker from its history (manual overrides win)."""
    if issuer_ids:
        session.execute(_REFRESH_TICKERS, {"ids": list(issuer_ids)})


_LINK_AMENDMENTS = text(
    """
    UPDATE filing AS a
    SET amends_filing_id = (
        SELECT o.id
        FROM filing AS o
        WHERE o.source = a.source
          AND o.issuer_id = a.issuer_id
          AND o.form_type = replace(a.form_type, '/A', '')
          AND o.filed_date <= a.filed_date
          AND (a.date_of_orig_sub IS NULL OR o.filed_date = a.date_of_orig_sub)
          AND EXISTS (
              SELECT 1 FROM filing_owner AS fo1
              JOIN filing_owner AS fo2 ON fo2.filer_id = fo1.filer_id
              WHERE fo1.filing_id = o.id AND fo2.filing_id = a.id
          )
        ORDER BY o.filed_date DESC, o.accession DESC
        LIMIT 1
    )
    WHERE a.source = 'sec'
      AND a.form_type LIKE '%/A'
      AND a.form_type = ANY(:forms)
      AND a.amends_filing_id IS NULL
      AND a.issuer_id = ANY(:ids)
    """
)

_SUPERSEDE = text(
    """
    WITH latest AS (
        SELECT DISTINCT ON (amends_filing_id) amends_filing_id AS original_id, id AS latest_id
        FROM filing
        WHERE amends_filing_id IS NOT NULL AND issuer_id = ANY(:ids) AND form_type = ANY(:forms)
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


def link_amendments(session: Session, issuer_ids: Sequence[int]) -> None:
    """Link /A filings to the filing they amend and mark older versions superseded (ING-8).

    The original is the same issuer's same form, filed on the amendment's "date of original
    submission", sharing at least one reporting owner. Unmatched amendments stay current. Other
    forms of the same issuers (Schedules 13D/G, Form 144) chain their own amendments.
    """
    if not issuer_ids:
        return
    params = {"ids": list(issuer_ids), "forms": sorted(OWNERSHIP_FORMS)}
    session.execute(_LINK_AMENDMENTS, params)
    session.execute(_SUPERSEDE, params)
