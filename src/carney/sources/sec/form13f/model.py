"""Parsed 13F filings, independent of where they came from (XML or the quarterly data sets).

Both parsers hand raw strings to ``make_holding`` and the helpers here, so the two paths clean
and flag values the same way (13F-1, NF-R3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

from carney.sources.identifiers import cusip as cusips

#: Bump when parsing changes, so stored filings can be parsed again (ING-7).
PARSER_VERSION = "form13f-1"
FORMS_13F = frozenset({"13F-HR", "13F-HR/A", "13F-NT", "13F-NT/A"})
#: ``filing.dataset`` of filings loaded from the quarterly data sets.
DATASET = "sec-form13f"
#: Filings made from this day report values in dollars; earlier ones in thousands of dollars.
DOLLARS_FROM = date(2023, 1, 3)

HOLDINGS, NOTICE, COMBINATION = "holdings", "notice", "combination"
RESTATEMENT, NEW_HOLDINGS = "restatement", "new_holdings"

_FIGI_RE = re.compile(r"^[A-Z0-9]{12}$")
_MAX_BIGINT = 2**63 - 1
_AMOUNT_TYPES = frozenset({"SH", "PRN"})
_PUT_CALL = frozenset({"PUT", "CALL"})
_DISCRETION = frozenset({"SOLE", "DFND", "OTR"})


class HoldingRow(NamedTuple):
    """One information table row, cleaned; fields in ``holding_13f`` column order."""

    row_no: int
    cusip: str | None
    cusip_reported: str | None
    figi: str | None
    name: str | None
    title_of_class: str | None
    value: int | None
    amount: int | None
    amount_type: str | None
    put_call: str | None
    discretion: str | None
    other_managers: str | None
    voting_sole: int | None
    voting_shared: int | None
    voting_none: int | None
    flags: list[str] | None


@dataclass
class Form13F:
    accession: str
    form_type: str
    manager_cik: str
    manager_name: str
    period_of_report: date
    filed_date: date
    accepted_at: datetime | None = None
    report_type: str = HOLDINGS
    amendment_no: int | None = None
    amendment_type: str | None = None
    entry_total: int | None = None
    value_total: int | None = None
    confidential_omitted: bool | None = None
    other_included_count: int | None = None
    #: Summary page: other managers included in this report.
    included_managers: list[dict[str, Any]] = field(default_factory=list)
    #: Cover page: other managers reporting for this manager.
    other_managers: list[dict[str, Any]] = field(default_factory=list)
    file_number: str | None = None
    crd_number: str | None = None
    sec_file_number: str | None = None
    holdings: list[HoldingRow] = field(default_factory=list)
    #: Ingestion path: "edgar" (per-filing XML) or "sec-form13f" (data set).
    dataset: str = "edgar"
    #: The manager name is EDGAR's conformed name from the submission header (authoritative,
    #: so it may update the filer's name; data set names are as typed on the cover page).
    name_is_conformed: bool = False
    #: These rows continue a filing read earlier from the same data set.
    continuation: bool = False

    @property
    def is_amendment(self) -> bool:
        return self.form_type.endswith("/A")

    @property
    def quarter(self) -> date:
        return quarter_end(self.period_of_report)

    @property
    def value_unit(self) -> int:
        return 1000 if self.filed_date < DOLLARS_FROM else 1


def quarter_end(day: date) -> date:
    """The last day of the calendar quarter containing ``day``."""
    first_of_next = (
        date(day.year + 1, 1, 1)
        if day.month >= 10
        else date(day.year, 3 * ((day.month - 1) // 3) + 4, 1)
    )
    return first_of_next - timedelta(days=1)


def clean_text(value: str | None) -> str | None:
    """Whitespace runs collapsed to single spaces; None when nothing is left."""
    if not value:
        return None
    return " ".join(value.split()) or None


def parse_int(value: str | None) -> tuple[int | None, str | None]:
    """An integer from a reported number: (value, flag). Blank is (None, None); fractions are
    rounded (flag ``fraction``); anything unreadable is (None, ``bad``)."""
    if not value:
        return None, None
    if len(value) < 19 and value.isascii() and value.isdigit():
        return int(value), None
    text = value.strip().replace(",", "").replace("$", "")
    if not text:
        return None, None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None, "bad"
    if not number.is_finite():
        return None, "bad"
    rounded = int(number.to_integral_value())
    if abs(rounded) > _MAX_BIGINT:
        return None, "bad"
    return rounded, (None if rounded == number else "fraction")


def parse_bool(value: str | None) -> bool | None:
    v = (value or "").strip().lower()
    if v in {"y", "yes", "true", "1"}:
        return True
    if v in {"n", "no", "false", "0"}:
        return False
    return None


def report_type(value: str | None, form_type: str) -> str:
    v = (value or "").upper()
    if "COMBINATION" in v:
        return COMBINATION
    if "NOTICE" in v:
        return NOTICE
    if "HOLDINGS" in v:
        return HOLDINGS
    return NOTICE if form_type.startswith("13F-NT") else HOLDINGS


def amendment_type(value: str | None) -> str | None:
    v = (value or "").upper()
    if "RESTATEMENT" in v:
        return RESTATEMENT
    if "NEW" in v:
        return NEW_HOLDINGS
    return None


def manager_ref(
    *,
    seq: str | None = None,
    cik: str | None = None,
    file_number: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Another manager named on the cover or summary page, without empty fields."""
    ref: dict[str, Any] = {}
    seq_no, _ = parse_int(seq)
    if seq_no is not None:
        ref["seq"] = seq_no
    cik = (cik or "").strip()
    if cik.isdigit():
        ref["cik"] = cik.zfill(10)
    if clean_text(file_number):
        ref["file_number"] = clean_text(file_number)
    if clean_text(name):
        ref["name"] = clean_text(name)
    return ref


def _code(value: str | None, allowed: frozenset[str], flags: list[str]) -> str | None:
    v = (value or "").strip().upper()
    if not v:
        return None
    if v in allowed:
        return v
    flags.append("bad_code")
    return None


def make_holding(
    row_no: int,
    *,
    name: str | None,
    title_of_class: str | None,
    cusip: str | None,
    figi: str | None,
    value: str | None,
    amount: str | None,
    amount_type: str | None,
    put_call: str | None,
    discretion: str | None,
    other_managers: str | None,
    voting_sole: str | None,
    voting_shared: str | None,
    voting_none: str | None,
) -> HoldingRow:
    """Clean one reported row. Unreadable values become null, with a row flag saying so."""
    flags: list[str] = []
    normalized = cusips.normalize(cusip)
    if normalized.flag:
        flags.append(normalized.flag)
    reported = clean_text(cusip)
    figi_value = (figi or "").strip().upper() or None
    if figi_value is not None and not _FIGI_RE.match(figi_value):
        flags.append("bad_figi")
        figi_value = None
    value_int, value_flag = parse_int(value)
    if value_flag == "bad":
        flags.append("bad_value")
    amount_int, amount_flag = parse_int(amount)
    if amount_flag == "bad":
        flags.append("bad_amount")
    if "fraction" in (value_flag, amount_flag):
        flags.append("fraction")
    voting = []
    for raw in (voting_sole, voting_shared, voting_none):
        number, flag = parse_int(raw)
        if flag == "bad" and "bad_voting" not in flags:
            flags.append("bad_voting")
        voting.append(number)
    return HoldingRow(
        row_no=row_no,
        cusip=normalized.cusip,
        cusip_reported=reported if reported != normalized.cusip else None,
        figi=figi_value,
        name=clean_text(name),
        title_of_class=clean_text(title_of_class),
        value=value_int,
        amount=amount_int,
        amount_type=_code(amount_type, _AMOUNT_TYPES, flags),
        put_call=_code(put_call, _PUT_CALL, flags),
        discretion=_code(discretion, _DISCRETION, flags),
        other_managers=clean_text(other_managers),
        voting_sole=voting[0],
        voting_shared=voting[1],
        voting_none=voting[2],
        flags=flags or None,
    )
