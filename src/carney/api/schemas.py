"""Response models shared by the API routers.

Numbers that the database keeps as exact decimals (shares, prices, values) are sent as JSON
numbers; the CSV exports keep full precision.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from carney.db.models import Filer, Filing, FilingOwner, Issuer, Politician

TradeType = Literal[
    "open_market_buy",
    "open_market_sell",
    "grant_award",
    "option_exercise",
    "tax_withholding",
    "gift",
    "conversion",
    "other",
]
Role = Literal["director", "officer", "ten_percent_owner", "other"]

SEC_BROWSE = "https://www.sec.gov/cgi-bin/browse-edgar"


def issuer_sec_url(cik: str) -> str:
    return f"{SEC_BROWSE}?action=getcompany&CIK={cik}&owner=include&count=40"


def filer_sec_url(cik: str) -> str:
    return f"https://www.sec.gov/cgi-bin/own-disp?action=getowner&CIK={cik}"


class IssuerRef(BaseModel):
    id: int
    cik: str
    name: str
    ticker: str | None

    @classmethod
    def of(cls, issuer: Issuer) -> IssuerRef:
        return cls(id=issuer.id, cik=issuer.cik, name=issuer.name, ticker=issuer.ticker)


class PoliticianRef(BaseModel):
    """A member of Congress, or a report filer matched to no member (no Bioguide ID)."""

    id: int
    bioguide_id: str | None
    name: str
    #: house | senate
    chamber: str | None
    state: str | None
    district: int | None
    party: str | None

    @classmethod
    def of(cls, politician: Politician) -> PoliticianRef:
        return cls(
            id=politician.id,
            bioguide_id=politician.bioguide_id,
            name=politician.full_name,
            chamber=politician.chamber,
            state=politician.state,
            district=politician.district,
            party=politician.party,
        )


class FilerRef(BaseModel):
    id: int
    cik: str
    name: str
    #: person | entity (a guess from the name)
    kind: str

    @classmethod
    def of(cls, filer: Filer) -> FilerRef:
        return cls(id=filer.id, cik=filer.cik, name=filer.name, kind=filer.kind)


class Roles(BaseModel):
    is_director: bool
    is_officer: bool
    is_ten_percent_owner: bool
    is_other: bool
    officer_title: str | None
    other_text: str | None

    @classmethod
    def of(cls, owner: FilingOwner) -> Roles:
        return cls(
            is_director=owner.is_director,
            is_officer=owner.is_officer,
            is_ten_percent_owner=owner.is_ten_percent_owner,
            is_other=owner.is_other,
            officer_title=owner.officer_title,
            other_text=owner.other_text,
        )

    def describe(self) -> str:
        parts = []
        if self.is_director:
            parts.append("Director")
        if self.is_officer:
            parts.append(f"Officer ({self.officer_title})" if self.officer_title else "Officer")
        if self.is_ten_percent_owner:
            parts.append("10% owner")
        if self.is_other:
            parts.append(f"Other ({self.other_text})" if self.other_text else "Other")
        return ", ".join(parts)


class Owner(FilerRef):
    """A reporting owner of a filing, with their roles in it."""

    roles: Roles


class FilingRef(BaseModel):
    id: int
    accession: str
    form_type: str
    public_date: date
    accepted_at: datetime | None
    #: The original document on EDGAR (UI-9).
    url: str | None
    #: The filing this one amends, if it is an amendment.
    amends_filing_id: int | None
    #: edgar (per-filing document) | sec-form345 (quarterly data set)
    dataset: str

    @classmethod
    def of(cls, filing: Filing) -> FilingRef:
        return cls(
            id=filing.id,
            accession=filing.accession,
            form_type=filing.form_type,
            public_date=filing.public_date,
            accepted_at=filing.accepted_at,
            url=filing.url,
            amends_filing_id=filing.amends_filing_id,
            dataset=filing.dataset,
        )


class SourceFreshness(BaseModel):
    """How fresh a source's data is (UI-10)."""

    #: sec-insider | prices
    source: str
    label: str
    #: Latest public date loaded; for prices, the latest day with prices.
    latest_public_date: date | None
    last_success_at: datetime | None
    running: bool
