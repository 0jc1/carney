"""Parsed Form 144 notices (144-1). Filed electronically, as XML, since April 2023."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

#: Bump when parsing changes, so stored notices can be parsed again (ING-7).
PARSER_VERSION = "form144-1"
FORMS_144 = frozenset({"144", "144/A"})
#: Electronic filing of Form 144 became mandatory on 2023-04-13; earlier notices were on paper.
ELECTRONIC_FROM = date(2023, 4, 13)


@dataclass
class SaleLine:
    """One class of securities to be sold (Table 1 of the notice)."""

    class_title: str | None
    broker: str | None
    shares: Decimal | None
    value: Decimal | None
    outstanding: Decimal | None
    approx_sale_date: date | None
    exchange: str | None


@dataclass
class Notice144:
    accession: str
    form_type: str
    filed_date: date | None
    accepted_at: datetime | None
    issuer_cik: str
    issuer_name: str | None
    #: The person for whose account the securities are to be sold, as named in the notice.
    seller_name: str | None
    #: The seller's CIK: the header's REPORTING-OWNER, else the XML filer.
    seller_cik: str | None
    #: The seller's EDGAR name ("LAST FIRST"), from the header.
    seller_filer_name: str | None = None
    #: As filed: Director, Officer, 10% Securityholder, Other...
    relationships: list[str] = field(default_factory=list)
    lines: list[SaleLine] = field(default_factory=list)
    #: Securities sold by the seller in the past three months (Table 3), as filed.
    sold_past_3_months: list[dict] = field(default_factory=list)
    #: When a Rule 10b5-1 plan was adopted, if the notice says.
    plan_adoption_dates: list[date] = field(default_factory=list)
    notice_date: date | None = None
    previous_accession: str | None = None
    issuer_sic: str | None = None
    issuer_sic_description: str | None = None

    @property
    def amendment(self) -> bool:
        return self.form_type.endswith("/A")

    @property
    def shares(self) -> Decimal | None:
        values = [line.shares for line in self.lines if line.shares is not None]
        return sum(values, Decimal(0)) if values else None

    @property
    def value(self) -> Decimal | None:
        values = [line.value for line in self.lines if line.value is not None]
        return sum(values, Decimal(0)) if values else None

    @property
    def approx_sale_date(self) -> date | None:
        dates = [line.approx_sale_date for line in self.lines if line.approx_sale_date]
        return min(dates) if dates else None
