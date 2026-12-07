"""Parsed Forms 3, 4 and 5, independent of where they came from (XML or bulk data sets)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

#: Bump when parsing or classification changes, so stored rows can be re-derived (ING-7).
PARSER_VERSION = "ownership-1"

#: The forms this module handles, with their amendments.
OWNERSHIP_FORMS = frozenset({"3", "3/A", "4", "4/A", "5", "5/A"})


@dataclass
class ReportingOwner:
    cik: str
    name: str
    is_director: bool = False
    is_officer: bool = False
    is_ten_percent_owner: bool = False
    is_other: bool = False
    officer_title: str | None = None
    other_text: str | None = None


@dataclass
class OwnershipRow:
    """One row of the non-derivative or derivative table: a transaction or a holding."""

    seq: int
    is_derivative: bool
    is_holding: bool
    security_title: str | None = None
    txn_date: date | None = None
    deemed_execution_date: date | None = None
    txn_form_type: str | None = None
    txn_code: str | None = None
    equity_swap: bool | None = None
    timeliness: str | None = None
    shares: Decimal | None = None
    price: Decimal | None = None
    acquired_disposed: str | None = None
    shares_owned_after: Decimal | None = None
    value_owned_after: Decimal | None = None
    direct_indirect: str | None = None
    nature_of_ownership: str | None = None
    conversion_price: Decimal | None = None
    exercise_date: date | None = None
    expiration_date: date | None = None
    underlying_title: str | None = None
    underlying_shares: Decimal | None = None
    footnote_ids: list[str] = field(default_factory=list)
    # Derived by ``classify``:
    trade_type: str | None = None
    value: Decimal | None = None
    #: Data quality problems found in the reported numbers (see ``classify.price_flags``).
    flags: list[str] = field(default_factory=list)
    is_10b5_1: bool = False
    plan_basis: str | None = None


@dataclass
class OwnershipFiling:
    accession: str
    form_type: str
    issuer_cik: str
    issuer_name: str
    issuer_ticker: str | None = None
    period_of_report: date | None = None
    filed_date: date | None = None
    accepted_at: datetime | None = None
    date_of_orig_sub: date | None = None
    owners: list[ReportingOwner] = field(default_factory=list)
    rows: list[OwnershipRow] = field(default_factory=list)
    footnotes: dict[str, str] = field(default_factory=dict)
    remarks: str | None = None
    aff10b5one: bool | None = None
    not_subject_to_section16: bool | None = None
    no_securities_owned: bool | None = None
    schema_version: str | None = None
    issuer_sic: str | None = None
    issuer_sic_description: str | None = None
    #: Ingestion path: "edgar" (per-filing XML) or "sec-form345" (quarterly data set).
    dataset: str = "edgar"

    @property
    def is_amendment(self) -> bool:
        return self.form_type.endswith("/A")

    @property
    def base_form(self) -> str:
        return self.form_type.removesuffix("/A")
