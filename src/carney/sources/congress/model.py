"""What a Congress report says, as both chambers' parsers produce it, ready to load."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from carney.sources.congress.assets import asset_key


@dataclass
class TxnRow:
    """One transaction as the report states it (CG-2)."""

    row_no: int
    #: The House's transaction ID, shown on amended reports.
    clerk_id: str | None
    #: self | spouse | joint | dependent
    owner: str
    asset_text: str
    stated_ticker: str | None
    #: The House's code ("ST") or the Senate's type ("Stock"), and the class it stands for.
    asset_type: str | None
    asset_class: str
    #: purchase | sale | partial_sale | exchange
    txn_type: str
    txn_date: date
    notification_date: date | None
    amount_low: int
    amount_high: int | None
    amount_text: str
    #: new | amended (as the report says)
    filing_status: str | None = None
    subholding_of: str | None = None
    location: str | None = None
    description: str | None = None
    comment: str | None = None

    @property
    def asset_key(self) -> str:
        return asset_key(self.stated_ticker, self.asset_text)


@dataclass
class Report:
    """A report to load: what the index says about it, and what could be read from it."""

    #: house | senate (``filing.source``)
    source: str
    doc_id: str
    #: ``filing.dataset``: house-fd | senate-efd
    dataset: str
    filed_date: date
    url: str
    #: electronic | paper
    kind: str
    chamber: str
    filer_last: str
    filer_first: str
    filer_name: str
    state_dst: str | None
    #: parsed | unparsed | failed
    parse_status: str
    unparsed_reason: str | None = None
    pages: int | None = None
    signed_on: date | None = None
    #: The report amends an earlier one (Senate titles say so).
    amendment: bool = False
    rows: list[TxnRow] = field(default_factory=list)
