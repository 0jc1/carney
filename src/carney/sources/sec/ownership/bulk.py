"""SEC Insider Transactions Data Sets (DS-3): Forms 3/4/5 for a calendar quarter in tab-separated
files, used for the 2020+ backfill (ING-9).

The files carry the same content as the XML filings, minus the acceptance time and the issuer's
SIC code, so rows are converted to the same ``OwnershipFiling`` as the XML parser produces. They
are less exact: numbers are rounded to 2 decimals, and the nature-of-ownership column is often
misaligned (repaired by ``realign_natures``). Filings fetched as XML later replace these rows.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from carney.sources.sec.edgar import normalize_cik
from carney.sources.sec.ownership.classify import classify
from carney.sources.sec.ownership.model import OwnershipFiling, OwnershipRow, ReportingOwner

DATASETS_PAGE = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
DATASET = "sec-form345"
#: Refuse zip members that would inflate beyond this (NF-S4).
MAX_MEMBER_BYTES = 2 * 1024**3

_LINK_RE = re.compile(
    r'href="(?P<path>/files/[^"]*?/(?P<year>\d{4})q(?P<q>[1-4])_form345\.zip)"', re.IGNORECASE
)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}
_NO_TICKER = {"", "NONE", "N/A", "NA", "NULL", "-", "--"}
_WS_RE = re.compile(r"\s+")

# Column names per table. DERIV_TRANS spells its exercise date column "EXCERCISE_DATE".
_FN_SUFFIX = "_FN"


class DatasetError(ValueError):
    pass


@dataclass(frozen=True, order=True)
class DatasetRef:
    year: int
    quarter: int
    url: str

    @property
    def label(self) -> str:
        return f"{self.year}q{self.quarter}"

    @property
    def start(self) -> date:
        return date(self.year, 3 * self.quarter - 2, 1)

    @property
    def end(self) -> date:
        if self.quarter == 4:
            return date(self.year, 12, 31)
        next_start = date(self.year, 3 * self.quarter + 1, 1)
        return date.fromordinal(next_start.toordinal() - 1)


def list_datasets(page_html: str) -> list[DatasetRef]:
    """Data set zips linked from the SEC's listing page, oldest first.

    The page is the source of truth: the SEC has moved newer files to a different path prefix.
    """
    refs: dict[str, DatasetRef] = {}
    for m in _LINK_RE.finditer(page_html):
        ref = DatasetRef(int(m["year"]), int(m["q"]), "https://www.sec.gov" + m["path"])
        refs.setdefault(ref.label, ref)
    return sorted(refs.values())


def _date(value: str | None) -> date | None:
    """Data set dates look like ``27-DEC-2024``."""
    if not value:
        return None
    parts = value.strip().split("-")
    if len(parts) != 3:
        return None
    day, month, year = parts
    try:
        return date(int(year), _MONTHS[month.upper()], int(day))
    except (KeyError, ValueError):
        return None


def _decimal(value: str | None) -> Decimal | None:
    if not value or not value.strip():
        return None
    try:
        number = Decimal(value.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _bool(value: str | None) -> bool | None:
    v = (value or "").strip().lower()
    if v in {"1", "true", "y", "yes"}:
        return True
    if v in {"0", "false", "n", "no"}:
        return False
    return None


def _str(value: str | None) -> str | None:
    v = _WS_RE.sub(" ", value or "").strip()
    return v or None


def _code(value: str | None, allowed: str) -> str | None:
    v = (value or "").strip().upper()[:1]
    return v if v and v in allowed else None


def _footnote_ids(row: dict[str, str]) -> list[str]:
    ids: list[str] = []
    for column, value in row.items():
        if column.endswith(_FN_SUFFIX) and value:
            for fid in value.split(","):
                fid = fid.strip()
                if fid and fid not in ids:
                    ids.append(fid)
    return ids


def _read_table(zf: zipfile.ZipFile, members: dict[str, str], name: str) -> Iterator[dict]:
    member = members.get(name)
    if member is None:
        return
    info = zf.getinfo(member)
    if info.file_size > MAX_MEMBER_BYTES:
        raise DatasetError(f"{name} would expand to {info.file_size} bytes")
    with zf.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
        # Tab-separated, but fields containing double quotes are CSV-quoted ("" escapes).
        yield from csv.DictReader(text, delimiter="\t", quotechar='"', doublequote=True)


def _transaction_row(r: dict[str, str], *, derivative: bool) -> OwnershipRow:
    row = OwnershipRow(
        seq=0,
        is_derivative=derivative,
        is_holding=False,
        security_title=_str(r.get("SECURITY_TITLE")),
        txn_date=_date(r.get("TRANS_DATE")),
        deemed_execution_date=_date(r.get("DEEMED_EXECUTION_DATE")),
        txn_form_type=_str(r.get("TRANS_FORM_TYPE")),
        txn_code=(_str(r.get("TRANS_CODE")) or "").upper() or None,
        equity_swap=_bool(r.get("EQUITY_SWAP_INVOLVED")),
        timeliness=_code(r.get("TRANS_TIMELINESS"), "EL"),
        shares=_decimal(r.get("TRANS_SHARES")),
        price=_decimal(r.get("TRANS_PRICEPERSHARE")),
        acquired_disposed=_code(r.get("TRANS_ACQUIRED_DISP_CD"), "AD"),
        shares_owned_after=_decimal(r.get("SHRS_OWND_FOLWNG_TRANS")),
        value_owned_after=_decimal(r.get("VALU_OWND_FOLWNG_TRANS")),
        direct_indirect=_code(r.get("DIRECT_INDIRECT_OWNERSHIP"), "DI"),
        nature_of_ownership=_str(r.get("NATURE_OF_OWNERSHIP")),
        footnote_ids=_footnote_ids(r),
    )
    if derivative:
        _add_derivative_fields(row, r)
    return row


def _holding_row(r: dict[str, str], *, derivative: bool) -> OwnershipRow:
    row = OwnershipRow(
        seq=0,
        is_derivative=derivative,
        is_holding=True,
        security_title=_str(r.get("SECURITY_TITLE")),
        shares_owned_after=_decimal(r.get("SHRS_OWND_FOLWNG_TRANS")),
        value_owned_after=_decimal(r.get("VALU_OWND_FOLWNG_TRANS")),
        direct_indirect=_code(r.get("DIRECT_INDIRECT_OWNERSHIP"), "DI"),
        nature_of_ownership=_str(r.get("NATURE_OF_OWNERSHIP")),
        footnote_ids=_footnote_ids(r),
    )
    if derivative:
        _add_derivative_fields(row, r)
    return row


def _add_derivative_fields(row: OwnershipRow, r: dict[str, str]) -> None:
    row.conversion_price = _decimal(r.get("CONV_EXERCISE_PRICE"))
    row.exercise_date = _date(r.get("EXERCISE_DATE") or r.get("EXCERCISE_DATE"))
    row.expiration_date = _date(r.get("EXPIRATION_DATE"))
    row.underlying_title = _str(r.get("UNDLYNG_SEC_TITLE"))
    row.underlying_shares = _decimal(r.get("UNDLYNG_SEC_SHARES"))


def _owner(r: dict[str, str]) -> ReportingOwner | None:
    cik = _str(r.get("RPTOWNERCIK"))
    if not cik or not cik.isdigit():
        return None
    roles = {part.strip().lower() for part in (r.get("RPTOWNER_RELATIONSHIP") or "").split(",")}
    return ReportingOwner(
        cik=normalize_cik(cik),
        name=_str(r.get("RPTOWNERNAME")) or "",
        is_director="director" in roles,
        is_officer="officer" in roles,
        is_ten_percent_owner="tenpercentowner" in roles,
        is_other="other" in roles,
        officer_title=_str(r.get("RPTOWNER_TITLE")),
        other_text=_str(r.get("RPTOWNER_TXT")),
    )


def _sk(r: dict[str, str], column: str) -> int:
    value = (r.get(column) or "").strip()
    return int(value) if value.isdigit() else 0


def realign_natures(rows: list[OwnershipRow]) -> bool:
    """Undo a defect in the data sets' nature-of-ownership column; True if rows were changed.

    The data sets list a table's natures of ownership in order from its first row, rather than
    on the indirect rows they belong to, so a direct row ahead of indirect ones shifts every
    nature up a row (in 2024 Q4, about 2,000 of 56,000 tables). The tell is a direct row with a
    nature. When the number of natures equals the number of indirect rows they are moved back
    onto those rows, in order; otherwise the rows are left alone.
    """
    if not any(r.direct_indirect == "D" and r.nature_of_ownership for r in rows):
        return False
    natures = [r.nature_of_ownership for r in rows if r.nature_of_ownership]
    indirect = [r for r in rows if r.direct_indirect == "I"]
    if len(natures) != len(indirect):
        return False
    for r in rows:
        r.nature_of_ownership = None
    for r, nature in zip(indirect, natures, strict=True):
        r.nature_of_ownership = nature
    return True


def read_dataset(path: Path) -> Iterator[OwnershipFiling]:
    """Yield every filing in a quarterly data set zip, in accession order."""
    with zipfile.ZipFile(path) as zf:
        members = {n.rsplit("/", 1)[-1].upper(): n for n in zf.namelist()}
        if "SUBMISSION.TSV" not in members:
            raise DatasetError(f"{path.name} has no SUBMISSION.tsv")
        submissions = {r["ACCESSION_NUMBER"]: r for r in _read_table(zf, members, "SUBMISSION.TSV")}

        owners: dict[str, list[ReportingOwner]] = defaultdict(list)
        for r in _read_table(zf, members, "REPORTINGOWNER.TSV"):
            owner = _owner(r)
            if owner is not None:
                owners[r["ACCESSION_NUMBER"]].append(owner)

        footnotes: dict[str, dict[str, str]] = defaultdict(dict)
        for r in _read_table(zf, members, "FOOTNOTES.TSV"):
            fid, text = _str(r.get("FOOTNOTE_ID")), _str(r.get("FOOTNOTE_TXT"))
            if fid and text:
                footnotes[r["ACCESSION_NUMBER"]][fid] = text

        tables: dict[str, list[tuple[int, int, OwnershipRow]]] = defaultdict(list)
        sources = (
            ("NONDERIV_TRANS.TSV", "NONDERIV_TRANS_SK", 0, False, False),
            ("NONDERIV_HOLDING.TSV", "NONDERIV_HOLDING_SK", 1, False, True),
            ("DERIV_TRANS.TSV", "DERIV_TRANS_SK", 2, True, False),
            ("DERIV_HOLDING.TSV", "DERIV_HOLDING_SK", 3, True, True),
        )
        for name, sk_column, order, derivative, holding in sources:
            for r in _read_table(zf, members, name):
                row = (
                    _holding_row(r, derivative=derivative)
                    if holding
                    else _transaction_row(r, derivative=derivative)
                )
                tables[r["ACCESSION_NUMBER"]].append((order, _sk(r, sk_column), row))

    for accession in sorted(submissions):
        s = submissions[accession]
        issuer_cik = _str(s.get("ISSUERCIK"))
        if not issuer_cik or not issuer_cik.isdigit() or not owners.get(accession):
            continue
        ticker = (_str(s.get("ISSUERTRADINGSYMBOL")) or "").upper()
        ordered = sorted(tables.get(accession, []), key=lambda t: t[:2])
        rows = [row for _, _, row in ordered]
        for order in {o for o, _, _ in ordered}:
            realign_natures([row for o, _, row in ordered if o == order])
        for seq, row in enumerate(rows):
            row.seq = seq
        filing = OwnershipFiling(
            accession=accession,
            form_type=(_str(s.get("DOCUMENT_TYPE")) or "").upper(),
            issuer_cik=normalize_cik(issuer_cik),
            issuer_name=_str(s.get("ISSUERNAME")) or "",
            issuer_ticker=None if ticker in _NO_TICKER else ticker,
            period_of_report=_date(s.get("PERIOD_OF_REPORT")),
            filed_date=_date(s.get("FILING_DATE")),
            date_of_orig_sub=_date(s.get("DATE_OF_ORIG_SUB")),
            owners=owners[accession],
            rows=rows,
            footnotes=footnotes.get(accession, {}),
            remarks=_str(s.get("REMARKS")),
            aff10b5one=_bool(s.get("AFF10B5ONE")),
            not_subject_to_section16=_bool(s.get("NOT_SUBJECT_SEC16")),
            no_securities_owned=_bool(s.get("NO_SECURITIES_OWNED")),
            dataset=DATASET,
        )
        if filing.form_type and filing.filed_date:
            yield classify(filing)
