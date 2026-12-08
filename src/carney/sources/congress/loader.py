"""Loading Congress reports (both chambers): the ``filing`` row, the document and its rows.

- The filing's public date is its filing date (ING-6, BT-1): Congress reports carry no time.
- Rows read from the document replace the previous parse; rows entered by hand stay (CG-6).
- Each row's reporting lag is the filing date minus the trade date; over ``late_days`` is late
  (CG-8). A trade dated after its report's filing date is flagged (NF-R3).
- An amending row supersedes the earlier row it restates: same member, owner, asset, type and
  trade date, in an earlier report (``relink_amendments``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from carney.db.models import CongressDocument, CongressTxn, Filing
from carney.db.models.congress import MANUAL, OCR, PARSED, TEXT
from carney.sources.congress.members import Filer, MemberIndex, parse_state_district, resolve_filer
from carney.sources.congress.model import Report, TxnRow

FORM_TYPE = "PTR"
#: Row flags (NF-R3).
TRADE_AFTER_FILING = "trade_after_filing"
NOTIFIED_BEFORE_TRADE = "notified_before_trade"


@dataclass(frozen=True)
class Loaded:
    filing_id: int
    politician_id: int
    rows: int


def row_checks(row: TxnRow, filed: date, late_days: int) -> tuple[int, bool, list[str]]:
    """Lag in days, late or not, and flags (CG-8, NF-R3)."""
    lag = (filed - row.txn_date).days
    flags = []
    if lag < 0:
        flags.append(TRADE_AFTER_FILING)
    if row.notification_date is not None and row.notification_date < row.txn_date:
        flags.append(NOTIFIED_BEFORE_TRADE)
    return lag, lag > late_days, flags


def txn_values(row: TxnRow) -> dict:
    return {
        "clerk_id": row.clerk_id,
        "owner": row.owner,
        "asset_text": row.asset_text,
        "stated_ticker": row.stated_ticker,
        "asset_type": row.asset_type,
        "asset_class": row.asset_class,
        "asset_key": row.asset_key,
        "txn_type": row.txn_type,
        "txn_date": row.txn_date,
        "notification_date": row.notification_date,
        "amount_low": row.amount_low,
        "amount_high": row.amount_high,
        "amount_text": row.amount_text,
        "filing_status": row.filing_status,
        "subholding_of": row.subholding_of,
        "location": row.location,
        "description": row.description,
        "comment": row.comment,
    }


def load_report(
    session: Session,
    report: Report,
    *,
    index: MemberIndex,
    parser_version: str,
    late_days: int,
    raw_document_id: int | None = None,
    discovered_at: datetime | None = None,
) -> Loaded:
    """Insert or replace a report's filing, document and parsed rows; returns their ids."""
    values = {
        "form_type": FORM_TYPE,
        "filed_date": report.filed_date,
        "public_date": report.filed_date,
        "accepted_at": None,
        "dataset": report.dataset,
        "url": report.url,
        "parser_version": parser_version,
        "extra": {"amendment": True} if report.amendment else {},
    }
    if raw_document_id is not None:
        values["raw_document_id"] = raw_document_id
    stmt = insert(Filing).values(source=report.source, accession=report.doc_id, **values)
    filing_id = session.execute(
        stmt.on_conflict_do_update(
            index_elements=[Filing.source, Filing.accession],
            set_={**values, "updated_at": func.now()},
        ).returning(Filing.id)
    ).scalar_one()

    document = session.get(CongressDocument, filing_id)
    if document is None:
        state, district = parse_state_district(report.state_dst)
        filer = Filer(
            chamber=report.chamber,
            last_name=report.filer_last,
            first_name=report.filer_first,
            state=state,
            district=district,
            day=report.filed_date,
        )
        document = CongressDocument(
            filing_id=filing_id,
            politician_id=resolve_filer(session, index, filer),
            discovered_at=discovered_at,
        )
        session.add(document)
    document.chamber = report.chamber
    document.filer_name = report.filer_name
    document.state_dst = report.state_dst
    document.kind = report.kind
    document.parse_status = report.parse_status
    document.unparsed_reason = report.unparsed_reason
    document.pages = report.pages
    document.signed_on = report.signed_on
    document.txn_count = len(report.rows)
    session.flush()

    session.execute(
        delete(CongressTxn).where(
            CongressTxn.filing_id == filing_id, CongressTxn.method.in_([TEXT, OCR])
        )
    )
    if report.parse_status == PARSED and report.rows:
        rows = []
        for row in report.rows:
            lag, late, flags = row_checks(row, report.filed_date, late_days)
            rows.append(
                {
                    "filing_id": filing_id,
                    "politician_id": document.politician_id,
                    "row_no": row.row_no,
                    "method": TEXT,
                    "lag_days": lag,
                    "late": late,
                    "flags": flags,
                    **txn_values(row),
                }
            )
        session.execute(insert(CongressTxn), rows)
    # Rows entered by hand belong to the document's member, too.
    session.execute(
        update(CongressTxn)
        .where(CongressTxn.filing_id == filing_id, CongressTxn.method == MANUAL)
        .values(politician_id=document.politician_id)
    )
    relink_amendments(session, [document.politician_id])
    return Loaded(filing_id, document.politician_id, len(report.rows))


_RESET = text(
    """
    UPDATE congress_txn SET superseded_by_id = NULL
    WHERE politician_id = ANY(:politicians) AND superseded_by_id IS NOT NULL
    """
)
_RELINK = text(
    """
    WITH amending AS (
        SELECT t.id, t.politician_id, t.owner, t.asset_key, t.txn_type, t.txn_date,
               f.filed_date, f.accession
        FROM congress_txn AS t JOIN filing AS f ON f.id = t.filing_id
        WHERE t.politician_id = ANY(:politicians) AND t.filing_status = 'amended'
          AND NOT t.hidden
    ),
    -- Each earlier row restated by an amending row: the latest amendment wins.
    pairs AS (
        SELECT DISTINCT ON (o.id) o.id AS original_id, a.id AS amending_id
        FROM amending AS a
        JOIN congress_txn AS o
          ON o.politician_id = a.politician_id AND o.owner = a.owner
         AND o.asset_key = a.asset_key AND o.txn_type = a.txn_type AND o.txn_date = a.txn_date
         AND o.id <> a.id
        JOIN filing AS of ON of.id = o.filing_id
        WHERE (of.filed_date, of.accession) < (a.filed_date, a.accession)
        ORDER BY o.id, a.filed_date DESC, a.accession DESC
    )
    UPDATE congress_txn AS t SET superseded_by_id = p.amending_id
    FROM pairs AS p
    WHERE t.id = p.original_id
    """
)


def relink_amendments(session: Session, politician_ids: Iterable[int]) -> None:
    """Recompute which rows amending rows supersede, for these members."""
    ids = sorted(set(politician_ids))
    if ids:
        session.execute(_RESET, {"politicians": ids})
        session.execute(_RELINK, {"politicians": ids})


def current_rows(txn=CongressTxn) -> tuple:
    """Conditions for rows as they stand: not superseded, not hidden, and not replaced by a
    manual correction (CG-6). ``txn`` may be an alias of ``congress_txn``."""
    manual = aliased(CongressTxn)
    replaced = (
        select(manual.id)
        .where(
            manual.filing_id == txn.filing_id,
            manual.method == MANUAL,
            manual.corrects_row_no == txn.row_no,
            txn.method != MANUAL,
        )
        .exists()
    )
    return (txn.superseded_by_id.is_(None), txn.hidden.is_(False), ~replaced)
