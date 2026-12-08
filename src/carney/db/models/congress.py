"""Members of Congress (CG-7) and their trade reports (CG-1 to CG-8).

Members come from the public-domain congress-legislators project, keyed by their Bioguide ID.
A report's filer is matched to a member by chamber, state, district, name and term dates; a filer
that matches no one still gets a ``politician`` row (without a Bioguide ID), so no report is lost,
and the operator can link it to the right member later.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column, updated_at_column

#: ``chamber`` values.
HOUSE = "house"
SENATE = "senate"
CHAMBERS = (HOUSE, SENATE)


class Politician(Base):
    """A member of Congress, or a filer of Congress reports matched to no member yet."""

    __tablename__ = "politician"
    __table_args__ = (
        Index(
            "ix_politician_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
        Index(None, "last_name_key"),
    )

    id: Mapped[int] = bigint_pk()
    #: The Biographical Directory of Congress ID (e.g. "P000197"); NULL for unmatched filers.
    bioguide_id: Mapped[str | None] = mapped_column(String(8), unique=True)
    first_name: Mapped[str] = mapped_column(Text)
    last_name: Mapped[str] = mapped_column(Text)
    nickname: Mapped[str | None] = mapped_column(Text)
    #: "Nancy Pelosi": the official name when there is one.
    full_name: Mapped[str] = mapped_column(Text)
    #: The last name compared across sources (``congress.names.person_key``).
    last_name_key: Mapped[str] = mapped_column(Text)
    #: From the latest term (or, for an unmatched filer, the reports): house | senate.
    chamber: Mapped[str | None] = mapped_column(String(8))
    #: Two-letter postal code.
    state: Mapped[str | None] = mapped_column(String(2))
    #: House district (0 for at-large seats); NULL for senators.
    district: Mapped[int | None] = mapped_column(Integer)
    #: Democrat, Republican, Independent, ... as congress-legislators spells it.
    party: Mapped[str | None] = mapped_column(Text)
    #: The latest term's dates.
    term_start: Mapped[date | None] = mapped_column(Date)
    term_end: Mapped[date | None] = mapped_column(Date)
    #: Serving now (in congress-legislators' current list).
    current: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    #: An unmatched filer linked by hand to a member: their reports moved there, and later ones
    #: follow.
    merged_into_id: Mapped[int | None] = mapped_column(
        ForeignKey("politician.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class PoliticianTerm(Base):
    """One term in office: chamber, state, district and party have dates (CG-7)."""

    __tablename__ = "politician_term"
    __table_args__ = (
        UniqueConstraint("politician_id", "chamber", "start"),
        Index(None, "chamber", "state", "district"),
    )

    id: Mapped[int] = bigint_pk()
    politician_id: Mapped[int] = mapped_column(ForeignKey("politician.id", ondelete="CASCADE"))
    chamber: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(2))
    district: Mapped[int | None] = mapped_column(Integer)
    party: Mapped[str | None] = mapped_column(Text)
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)


class PoliticianCommittee(Base):
    """A current committee assignment. Only current ones are freely available (CG-7)."""

    __tablename__ = "politician_committee"

    politician_id: Mapped[int] = mapped_column(
        ForeignKey("politician.id", ondelete="CASCADE"), primary_key=True
    )
    #: congress-legislators' committee ID, e.g. "HSBA" (House Financial Services).
    committee_code: Mapped[str] = mapped_column(String(8), primary_key=True)
    committee_name: Mapped[str] = mapped_column(Text)
    #: house | senate | joint
    chamber: Mapped[str] = mapped_column(String(8))
    #: Chair, Ranking Member, ... or NULL for members.
    title: Mapped[str | None] = mapped_column(Text)
    rank: Mapped[int | None] = mapped_column(Integer)
    #: The date the committee list was loaded.
    as_of: Mapped[date] = mapped_column(Date)


#: ``congress_document.parse_status``
PARSED = "parsed"
UNPARSED = "unparsed"
FAILED = "failed"
#: ``congress_txn.method``: read from the document's text, typed in by hand (CG-6), or read by
#: OCR (CG-5, not built yet).
TEXT = "text"
MANUAL = "manual"
OCR = "ocr"


class CongressIndexEntry(Base):
    """A report listed by a chamber's index, waiting to be fetched (or done)."""

    __tablename__ = "congress_index_entry"
    __table_args__ = (Index(None, "status", "filing_date"),)

    #: house | senate
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    #: The House DocID or the Senate eFD report ID.
    doc_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    #: electronic | paper
    kind: Mapped[str] = mapped_column(String(12))
    filer_last: Mapped[str] = mapped_column(Text)
    filer_first: Mapped[str] = mapped_column(Text)
    #: As the index gives it ("Hon. Richard W. Allen").
    filer_name: Mapped[str] = mapped_column(Text)
    #: House only: "MO04".
    state_dst: Mapped[str | None] = mapped_column(String(8))
    filing_date: Mapped[date] = mapped_column(Date)
    url: Mapped[str] = mapped_column(Text)
    #: pending | done | failed (fetching failed too often; retried by hand)
    status: Mapped[str] = mapped_column(String(12), server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    extra: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    discovered_at: Mapped[datetime] = created_at_column()
    attempted_at: Mapped[datetime | None]


class CongressDocument(Base):
    """A Congress report (its ``filing`` row holds the dates and the link) and how it was read."""

    __tablename__ = "congress_document"
    __table_args__ = (Index(None, "politician_id"), Index(None, "parse_status"))

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing.id", ondelete="CASCADE"), primary_key=True
    )
    politician_id: Mapped[int] = mapped_column(ForeignKey("politician.id"))
    chamber: Mapped[str] = mapped_column(String(8))
    #: The filer as the report or index names them.
    filer_name: Mapped[str] = mapped_column(Text)
    state_dst: Mapped[str | None] = mapped_column(String(8))
    #: electronic | paper
    kind: Mapped[str] = mapped_column(String(12))
    #: parsed | unparsed (a scan, CG-4) | failed (unreadable; see parse_error)
    parse_status: Mapped[str] = mapped_column(String(12))
    #: Why it has no parsed rows.
    unparsed_reason: Mapped[str | None] = mapped_column(Text)
    pages: Mapped[int | None] = mapped_column(Integer)
    #: Rows read from the document (not counting rows entered by hand).
    txn_count: Mapped[int] = mapped_column(Integer, server_default="0")
    #: The date the member signed it, when the document gives one.
    signed_on: Mapped[date | None] = mapped_column(Date)
    #: When carney first saw it listed (for measuring how long reports take to appear).
    discovered_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class CongressTxn(Base):
    """One transaction in a Congress report (CG-2). Amounts are ranges, never one number (CG-3).

    Rows read from the document are replaced when it is parsed again; rows entered by hand
    (``method = manual``) are kept (CG-6). A manual row with ``corrects_row_no`` stands in for that
    parsed row; ``hidden`` hides a parsed row. An amending row supersedes the earlier row it
    restates (``superseded_by_id``).
    """

    __tablename__ = "congress_txn"
    __table_args__ = (
        UniqueConstraint("filing_id", "method", "row_no"),
        Index(None, "politician_id", "txn_date"),
        Index(None, "asset_key"),
        Index(None, "txn_date"),
        Index(
            "ix_congress_txn_flagged",
            "id",
            postgresql_where=text("cardinality(flags) > 0"),
        ),
    )

    id: Mapped[int] = bigint_pk()
    filing_id: Mapped[int] = mapped_column(ForeignKey("filing.id", ondelete="CASCADE"))
    politician_id: Mapped[int] = mapped_column(ForeignKey("politician.id"))
    #: Order in the document (or among the manual rows).
    row_no: Mapped[int] = mapped_column(Integer)
    #: text | manual | ocr
    method: Mapped[str] = mapped_column(String(8))
    #: A manual row standing in for this parsed row.
    corrects_row_no: Mapped[int | None] = mapped_column(Integer)
    #: A parsed row hidden by hand (wrong, or not a transaction).
    hidden: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    #: The House's transaction ID (on amended reports).
    clerk_id: Mapped[str | None] = mapped_column(String(32))
    #: self | spouse | joint | dependent
    owner: Mapped[str] = mapped_column(String(12))
    asset_text: Mapped[str] = mapped_column(Text)
    #: In SEC style (BRK-B), when the report states one.
    stated_ticker: Mapped[str | None] = mapped_column(String(16))
    #: The House's code ("ST") or the Senate's type ("Stock Option").
    asset_type: Mapped[str | None] = mapped_column(String(64))
    #: stock | etf | option | fund | bond | government | crypto | other
    asset_class: Mapped[str] = mapped_column(String(12))
    #: Identifies the asset for mapping to a security (S-31).
    asset_key: Mapped[str] = mapped_column(Text)
    #: purchase | sale | partial_sale | exchange
    txn_type: Mapped[str] = mapped_column(String(16))
    txn_date: Mapped[date] = mapped_column(Date)
    notification_date: Mapped[date | None] = mapped_column(Date)
    amount_low: Mapped[int] = mapped_column(BigInteger)
    #: NULL for open-ended ranges ("Over $50,000,000").
    amount_high: Mapped[int | None] = mapped_column(BigInteger)
    amount_text: Mapped[str] = mapped_column(Text)
    #: new | amended, as the report says.
    filing_status: Mapped[str | None] = mapped_column(String(12))
    subholding_of: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    #: Days from the trade to the report's filing date, and whether that is late (CG-8).
    lag_days: Mapped[int] = mapped_column(Integer)
    late: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    #: Data-quality flags (NF-R3): trade_after_filing, ...
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'::varchar[]")
    )
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("congress_txn.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at_column()


#: ``congress_asset_map.status``
PENDING_ASSET = "pending"
MAPPED_ASSET = "mapped"
NOT_SECURITY = "not_security"
UNRESOLVED = "unresolved"
ASSET_STATUSES = (PENDING_ASSET, MAPPED_ASSET, NOT_SECURITY, UNRESOLVED)


class CongressAssetMap(Base):
    """What a reported asset is (ID-3): one row per ``congress_txn.asset_key``, with its ticker,
    company and priced security when it is a listed security."""

    __tablename__ = "congress_asset_map"
    __table_args__ = (
        Index(None, "status", "rows"),
        Index(None, "ticker"),
        Index(None, "issuer_id"),
        Index(None, "security_id"),
    )

    asset_key: Mapped[str] = mapped_column(Text, primary_key=True)
    #: pending | mapped | not_security (bonds, Treasuries, crypto, private funds) | unresolved
    status: Mapped[str] = mapped_column(String(16), server_default=PENDING_ASSET)
    #: stated_ticker | ticker_history | name | class | override
    method: Mapped[str | None] = mapped_column(String(16))
    #: high | low
    confidence: Mapped[str | None] = mapped_column(String(8))
    #: SEC style (BRK-B). An option's is its underlying's.
    ticker: Mapped[str | None] = mapped_column(String(16))
    issuer_id: Mapped[int | None] = mapped_column(ForeignKey("issuer.id", ondelete="SET NULL"))
    security_id: Mapped[int | None] = mapped_column(ForeignKey("security.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    #: As reported (the most common spelling), with the ticker it states and its class.
    asset_text: Mapped[str | None] = mapped_column(Text)
    stated_ticker: Mapped[str | None] = mapped_column(String(16))
    asset_class: Mapped[str | None] = mapped_column(String(12))
    #: Rows reporting it, and their latest trade date.
    rows: Mapped[int] = mapped_column(Integer, server_default="0")
    last_txn_date: Mapped[date | None] = mapped_column(Date)
    resolved_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class CongressAssetOverride(Base):
    """The operator's mapping for a reported asset (ID-4): a ticker, a company, or "not a
    listed security". Wins over every other source and survives remapping."""

    __tablename__ = "congress_asset_override"

    asset_key: Mapped[str] = mapped_column(Text, primary_key=True)
    ticker: Mapped[str | None] = mapped_column(String(16))
    issuer_cik: Mapped[str | None] = mapped_column(String(10))
    no_security: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
