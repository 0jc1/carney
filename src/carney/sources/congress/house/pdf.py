"""House PTRs filed electronically (CG-2): the PDF's transaction table, read from word positions.

pdfplumber's table extraction merges rows on these PDFs, so the parser reads words instead. The
header line ("ID Owner Asset Transaction Type Date Notification Date Amount Cap. Gains > $200?")
gives each column's position, repeated on every page. A transaction starts on a line with a date
in the Date column; the asset name and the amount can wrap onto the lines below. Labelled lines
follow it: filing status (new or amended), subholding of, location, description and comments.
Their labels are drawn with filler glyphs that come out as NUL characters ("F\\0\\0 S\\0\\0:").

Scanned (paper) reports have no text layer: ``ScannedDocumentError``. Anything else unexpected raises
``PtrParseError``, so the document is listed as failed rather than loaded half-read (CG-4).
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils import cluster_objects
from pdfplumber.utils.exceptions import PdfminerException

from carney.sources.congress.amounts import AmountError, parse_amount
from carney.sources.congress.assets import house_class, stated_ticker
from carney.sources.congress.model import TxnRow

PARSER_VERSION = "house-ptr-1"
#: Untrusted input limits (NF-S4).
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 200

# Quiet pdfminer's per-glyph warnings about the filler font.
logging.getLogger("pdfminer").setLevel(logging.ERROR)

OWNERS = {"": "self", "SP": "spouse", "JT": "joint", "DC": "dependent"}
TYPES = {"P": "purchase", "S": "sale", "S (PARTIAL)": "partial_sale", "E": "exchange"}
#: Labels of the lines under a transaction, without their filler glyphs.
LABELS = {
    "F S": "filing_status",
    "S O": "subholding_of",
    "L": "location",
    "D": "description",
    "C": "comment",
}
_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_LABEL = re.compile(r"^(F S|S O|L|D|C)\s*:\s*(.*)$")
_TOLERANCE = 3.0


class PtrParseError(ValueError):
    """The PDF isn't a PTR carney can read."""


class ScannedDocumentError(PtrParseError):
    """No text layer: a scanned paper report."""

    def __init__(self, message: str, pages: int | None = None) -> None:
        super().__init__(message)
        self.pages = pages


@dataclass
class HousePtr:
    doc_id: str | None
    name: str | None
    status: str | None
    state_dst: str | None
    signed_on: date | None
    pages: int
    rows: list[TxnRow] = field(default_factory=list)


@dataclass
class _Columns:
    id: float
    owner: float
    asset: float
    type: float
    date: float
    notification: float
    amount: float
    gains: float

    def of(self, x: float) -> str:
        x += _TOLERANCE
        if x < self.owner:
            return "id"
        if x < self.asset:
            return "owner"
        if x < self.type:
            return "asset"
        if x < self.date:
            return "type"
        if x < self.notification:
            return "date"
        if x < self.amount:
            return "notification"
        if x < self.gains:
            return "amount"
        return "gains"


@dataclass
class _Word:
    text: str
    x0: float
    #: The word was drawn with filler glyphs (a label or section title).
    filler: bool


def _lines(page) -> list[list[_Word]]:
    words = page.extract_words(keep_blank_chars=False)
    out = []
    for cluster in cluster_objects(words, "top", _TOLERANCE):
        line = [
            _Word(w["text"].replace("\x00", ""), w["x0"], "\x00" in w["text"])
            for w in sorted(cluster, key=lambda w: w["x0"])
        ]
        line = [w for w in line if w.text.strip()]
        if line:
            out.append(line)
    return out


def _text(words: list[_Word]) -> str:
    return " ".join(w.text for w in words).strip()


def _header(line: list[_Word]) -> _Columns | None:
    texts = [w.text for w in line]
    if not {"Owner", "Asset", "Amount"} <= set(texts) or "Notification" not in texts:
        return None
    x = {w.text: w.x0 for w in reversed(line)}
    transaction = x.get("Transaction")
    dates = [w.x0 for w in line if w.text == "Date" and (transaction is None or w.x0 > transaction)]
    if transaction is None or not dates:
        return None
    return _Columns(
        id=x.get("ID", 0.0),
        owner=x["Owner"],
        asset=x["Asset"],
        type=transaction,
        date=dates[0],
        notification=x["Notification"],
        amount=x["Amount"],
        gains=x.get("Cap.", x["Amount"] + 80),
    )


_HEADER_REST = {"Type", "Date", "Gains", ">", "$200?"}


def _day(text: str) -> date:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()  # noqa: DTZ007 (a calendar date)
    except ValueError as exc:
        raise PtrParseError(f"bad date {text!r}") from exc


@dataclass
class _Pending:
    clerk_id: list[str]
    owner: list[str]
    asset: list[str]
    type: list[str]
    date: str
    notification: str | None
    amount: list[str]
    labels: dict[str, list[str]] = field(default_factory=dict)
    current_label: str | None = None


def _finish(pending: _Pending, row_no: int) -> TxnRow:
    asset_text = " ".join(" ".join(pending.asset).split())
    if not asset_text:
        raise PtrParseError(f"row {row_no}: no asset")
    code = re.findall(r"\[([A-Z]{2})\]", asset_text)
    name = re.sub(r"\s*\[[A-Z]{2}\]\s*", " ", asset_text).strip()
    owner_raw = " ".join(pending.owner).upper()
    if owner_raw not in OWNERS:
        raise PtrParseError(f"row {row_no}: unknown owner {owner_raw!r}")
    type_raw = " ".join(pending.type).upper()
    if type_raw not in TYPES:
        raise PtrParseError(f"row {row_no}: unknown transaction type {type_raw!r}")
    try:
        amount = parse_amount(" ".join(pending.amount))
    except AmountError as exc:
        raise PtrParseError(f"row {row_no}: {exc}") from exc
    labels = {k: " ".join(" ".join(v).split()) or None for k, v in pending.labels.items()}
    status = (labels.get("filing_status") or "").lower() or None
    return TxnRow(
        row_no=row_no,
        clerk_id=" ".join(pending.clerk_id) or None,
        owner=OWNERS[owner_raw],
        asset_text=name,
        stated_ticker=stated_ticker(name),
        asset_type=code[-1] if code else None,
        asset_class=house_class(code[-1] if code else None),
        txn_type=TYPES[type_raw],
        txn_date=_day(pending.date),
        notification_date=_day(pending.notification) if pending.notification else None,
        amount_low=amount.low,
        amount_high=amount.high,
        amount_text=amount.text,
        filing_status=status,
        subholding_of=labels.get("subholding_of"),
        location=labels.get("location"),
        description=labels.get("description"),
        comment=labels.get("comment"),
    )


def parse_house_ptr(content: bytes) -> HousePtr:
    """Read an electronic House PTR. Raises ScannedDocumentError or PtrParseError."""
    if len(content) > MAX_BYTES:
        raise PtrParseError(f"{len(content)} bytes is more than the {MAX_BYTES} allowed")
    try:
        pdf = pdfplumber.open(io.BytesIO(content))
    except (PdfminerException, PDFSyntaxError) as exc:
        raise PtrParseError(f"not a readable PDF: {exc}") from exc
    with pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise PtrParseError(f"{len(pdf.pages)} pages is more than the {MAX_PAGES} allowed")
        if not any(page.chars for page in pdf.pages):
            raise ScannedDocumentError("no text layer (a scanned paper report)", len(pdf.pages))
        return _parse_pages(pdf)


def _parse_pages(pdf) -> HousePtr:
    out = HousePtr(None, None, None, None, None, len(pdf.pages))
    pending: _Pending | None = None
    columns: _Columns | None = None
    seen_header = done = False

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            out.rows.append(_finish(pending, len(out.rows) + 1))
            pending = None

    for page in pdf.pages:
        if done:
            break
        in_table = False
        for line in _lines(page):
            text = _text(line)
            if not seen_header:
                if m := re.match(r"Filing ID #(\d+)", text):
                    out.doc_id = m.group(1)
                elif text.startswith("Name:"):
                    out.name = text.removeprefix("Name:").strip()
                elif text.startswith("Status:"):
                    out.status = text.removeprefix("Status:").strip()
                elif text.startswith("State/District:"):
                    out.state_dst = text.removeprefix("State/District:").strip()
            if (found := _header(line)) is not None:
                columns, seen_header, in_table = found, True, True
                continue
            if not in_table or columns is None:
                continue
            if {w.text for w in line} <= _HEADER_REST:
                continue
            if text.startswith("*") or "asset-type-codes" in text:
                continue
            # A section title (drawn with filler glyphs, left of the table) ends the table.
            if (
                line[0].filler
                and line[0].x0 < columns.owner - _TOLERANCE
                and not _LABEL.match(text)
            ):
                flush()
                done = True
                break
            if "CERTIFY" in text:
                flush()
                done = True
                break
            cells: dict[str, list[_Word]] = {}
            for w in line:
                cells.setdefault(columns.of(w.x0), []).append(w)
            date_words = [w.text for w in cells.get("date", []) if _DATE.match(w.text)]
            type_words = [w.text.upper() for w in cells.get("type", [])]
            if date_words and type_words and type_words[0] in {"P", "S", "E"}:
                flush()
                notification = [
                    w.text for w in cells.get("notification", []) if _DATE.match(w.text)
                ]
                pending = _Pending(
                    clerk_id=[w.text for w in cells.get("id", [])],
                    owner=[w.text for w in cells.get("owner", [])],
                    asset=[w.text for w in cells.get("asset", [])],
                    type=[w.text for w in cells.get("type", [])],
                    date=date_words[0],
                    notification=notification[0] if notification else None,
                    amount=[w.text for w in cells.get("amount", [])],
                )
                continue
            if pending is None:
                raise PtrParseError(f"text before the first transaction: {text[:80]!r}")
            if m := _LABEL.match(text):
                pending.current_label = LABELS[m.group(1)]
                pending.labels[pending.current_label] = [m.group(2)]
            elif pending.current_label is not None:
                pending.labels[pending.current_label].append(text)
            else:
                pending.asset += [w.text for w in cells.get("asset", [])]
                pending.type += [w.text for w in cells.get("type", [])]
                pending.amount += [w.text for w in cells.get("amount", [])]
                pending.owner += [w.text for w in cells.get("owner", [])]
    flush()
    if not seen_header:
        raise PtrParseError("no transaction table")
    out.signed_on = _signed(pdf)
    return out


def _signed(pdf) -> date | None:
    text = pdf.pages[-1].extract_text() or ""
    m = re.search(r"Digitally Signed:.*?(\d{2}/\d{2}/\d{4})", text)
    return _day(m.group(1)) if m else None
