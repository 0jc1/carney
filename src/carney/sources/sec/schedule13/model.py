"""Parsed Schedules 13D and 13G, whether read from the structured XML (December 2024 onward) or,
best-effort, from a legacy HTML or text filing (13D-1, 13D-2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

#: Bump when parsing changes, so stored filings can be parsed again (ING-7).
PARSER_VERSION = "schedule13-1"

#: Legacy form types (HTML or text) and the structured XML ones (from December 2024).
LEGACY_FORMS = frozenset({"SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A"})
XML_FORMS = frozenset({"SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A"})
FORMS_13DG = LEGACY_FORMS | XML_FORMS

#: How a stake was read.
XML, TEXT = "xml", "text"
#: How sure the shares and percent are: every reporting person's read from the XML or from
#: consistent cover pages (high); some of them (low); none (none).
HIGH, LOW, NONE = "high", "low", "none"


def schedule_of(form_type: str) -> str:
    """13D (activist: may seek to influence control) or 13G (passive)."""
    return "13D" if "13D" in form_type else "13G"


@dataclass
class StakePerson:
    """One reporting person's cover page."""

    row_no: int
    name: str | None
    cik: str | None = None
    sole_voting: Decimal | None = None
    shared_voting: Decimal | None = None
    sole_dispositive: Decimal | None = None
    shared_dispositive: Decimal | None = None
    #: Aggregate amount beneficially owned (row 11 of a 13D, row 9 of a 13G).
    shares: Decimal | None = None
    #: Percent of class (row 13 of a 13D, row 11 of a 13G), 0 to 100.
    percent: Decimal | None = None
    #: Type of reporting person codes, such as "IA, HC".
    types: str | None = None


@dataclass
class StakeFiling:
    accession: str
    form_type: str
    filed_date: date | None
    accepted_at: datetime | None
    issuer_cik: str
    issuer_name: str | None
    #: The FILED BY filer: who the stake history follows (13D-3).
    filer_cik: str | None
    filer_name: str | None
    method: str
    confidence: str
    issuer_sic: str | None = None
    issuer_sic_description: str | None = None
    amendment_no: int | None = None
    #: The filing an amendment amends, when the filing says (XML only).
    previous_accession: str | None = None
    cusip: str | None = None
    class_title: str | None = None
    #: The date of the event that required the filing.
    event_date: date | None = None
    #: Item 4 of a 13D: the purpose of the transaction.
    purpose: str | None = None
    #: A 13G's rule: 13d-1(b), (c) or (d).
    rule: str | None = None
    persons: list[StakePerson] = field(default_factory=list)

    @property
    def schedule(self) -> str:
        return schedule_of(self.form_type)

    @property
    def amendment(self) -> bool:
        return self.form_type.endswith("/A")

    @property
    def shares(self) -> Decimal | None:
        """The group's stake: the largest any reporting person reports (persons in a group
        usually report the same shares, so they are not added up)."""
        values = [p.shares for p in self.persons if p.shares is not None]
        return max(values) if values else None

    @property
    def percent(self) -> Decimal | None:
        values = [p.percent for p in self.persons if p.percent is not None]
        return max(values) if values else None
