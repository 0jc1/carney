"""Rows of Congress reports entered by hand (CG-4, CG-6).

A scanned report has no parsed rows; its rows can be typed in. A parsed row that is wrong can be
corrected (a manual row with ``corrects_row_no`` stands in for it) or hidden. Manual rows are
never touched by re-parsing (``loader.load_report`` replaces only rows read from the document).
Each change recomputes the row's lag and checks, which rows amending rows supersede, and the
asset's mapping.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carney.db.models import CongressDocument, CongressTxn, Filing
from carney.db.models.congress import MANUAL
from carney.sources.congress import assets
from carney.sources.congress.amounts import parse_amount
from carney.sources.congress.loader import relink_amendments, row_checks, txn_values
from carney.sources.congress.model import TxnRow


class ManualRowError(ValueError):
    """The row can't be saved as given (shown at its field)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class RowInput:
    owner: str
    asset_text: str
    ticker: str | None
    asset_class: str
    txn_type: str
    txn_date: date
    notification_date: date | None
    amount: str
    filing_status: str = "new"
    description: str | None = None
    comment: str | None = None
    corrects_row_no: int | None = None


def _row(values: RowInput, row_no: int) -> TxnRow:
    try:
        amount = parse_amount(values.amount)
    except ValueError as exc:
        raise ManualRowError("amount", str(exc)) from exc
    ticker = None
    if values.ticker and values.ticker.strip():
        ticker = assets.clean_ticker(values.ticker)
        if ticker is None:
            raise ManualRowError("ticker", f"{values.ticker!r} is not a ticker")
    return TxnRow(
        row_no=row_no,
        clerk_id=None,
        owner=values.owner,
        asset_text=" ".join(values.asset_text.split()),
        stated_ticker=ticker,
        asset_type=None,
        asset_class=values.asset_class,
        txn_type=values.txn_type,
        txn_date=values.txn_date,
        notification_date=values.notification_date,
        amount_low=amount.low,
        amount_high=amount.high,
        amount_text=amount.text,
        filing_status=values.filing_status,
        description=values.description or None,
        comment=values.comment or None,
    )


def _check_correction(session: Session, filing_id: int, values: RowInput) -> None:
    if values.corrects_row_no is None:
        return
    exists = session.scalar(
        select(CongressTxn.id).where(
            CongressTxn.filing_id == filing_id,
            CongressTxn.method != MANUAL,
            CongressTxn.row_no == values.corrects_row_no,
        )
    )
    if exists is None:
        raise ManualRowError("corrects_row_no", f"the report has no row {values.corrects_row_no}")


def _apply(row: CongressTxn, parsed: TxnRow, filed: date, late_days: int) -> None:
    lag, late, flags = row_checks(parsed, filed, late_days)
    for column, value in txn_values(parsed).items():
        setattr(row, column, value)
    row.lag_days, row.late, row.flags = lag, late, flags


def add_row(
    session: Session, document: CongressDocument, values: RowInput, *, late_days: int
) -> CongressTxn:
    filing = session.get(Filing, document.filing_id)
    _check_correction(session, document.filing_id, values)
    row_no = (
        session.scalar(
            select(func.max(CongressTxn.row_no)).where(
                CongressTxn.filing_id == document.filing_id, CongressTxn.method == MANUAL
            )
        )
        or 0
    ) + 1
    row = CongressTxn(
        filing_id=document.filing_id,
        politician_id=document.politician_id,
        row_no=row_no,
        method=MANUAL,
        corrects_row_no=values.corrects_row_no,
    )
    _apply(row, _row(values, row_no), filing.filed_date, late_days)
    session.add(row)
    session.flush()
    relink_amendments(session, [document.politician_id])
    return row


def update_row(session: Session, row: CongressTxn, values: RowInput, *, late_days: int) -> None:
    if row.method != MANUAL:
        raise ManualRowError("row", "only rows entered by hand can be edited; correct it instead")
    filing = session.get(Filing, row.filing_id)
    _check_correction(session, row.filing_id, values)
    row.corrects_row_no = values.corrects_row_no
    _apply(row, _row(values, row.row_no), filing.filed_date, late_days)
    session.flush()
    relink_amendments(session, [row.politician_id])


def delete_row(session: Session, row: CongressTxn) -> None:
    if row.method != MANUAL:
        raise ManualRowError("row", "only rows entered by hand can be deleted; hide it instead")
    politician_id = row.politician_id
    session.delete(row)
    session.flush()
    relink_amendments(session, [politician_id])


def set_hidden(session: Session, row: CongressTxn, hidden: bool) -> None:
    row.hidden = hidden
    session.flush()
    relink_amendments(session, [row.politician_id])
