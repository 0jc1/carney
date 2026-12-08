"""CUSIP -> ticker and company mappings for 13F holdings (ID-1 to ID-4).

``cusip_map`` holds one row per CUSIP seen in 13F filings: what it was mapped to, from which
source and how sure that is, plus what the filings and SEC's 13(f) list call it. Mappings are kept
permanently (SRS Q-3); ``cusip_override`` holds the operator's corrections, which win over every
other source and survive remapping (ID-4).
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, created_at_column, updated_at_column

#: ``cusip_map.status``
PENDING = "pending"
MAPPED = "mapped"
UNLISTED = "unlisted"
NOT_FOUND = "not_found"
INVALID = "invalid"
STATUSES = (PENDING, MAPPED, UNLISTED, NOT_FOUND, INVALID)


class CusipMap(Base):
    """What a CUSIP in 13F filings is (ID-1, ID-2)."""

    __tablename__ = "cusip_map"
    __table_args__ = (
        Index(None, "status", "last_quarter", "value"),
        Index(None, "ticker"),
        Index(None, "issuer_id"),
        Index(None, "security_id"),
    )

    #: As normalized in ``holding_13f.cusip``; invalid ones are kept as filed (cleaned).
    cusip: Mapped[str] = mapped_column(Text, primary_key=True)
    #: pending | mapped (a US ticker) | unlisted (known, but no US equity listing: bonds,
    #: foreign-only, delisted) | not_found | invalid (fails the check digit)
    status: Mapped[str] = mapped_column(String(16), server_default=PENDING)
    #: SEC style (BRK-B).
    ticker: Mapped[str | None] = mapped_column(String(16))
    #: OpenFIGI's exchange code of the listing used (US is the US composite).
    exchange: Mapped[str | None] = mapped_column(Text)
    figi: Mapped[str | None] = mapped_column(String(12))
    composite_figi: Mapped[str | None] = mapped_column(String(12))
    share_class_figi: Mapped[str | None] = mapped_column(String(12))
    #: OpenFIGI's security type (Common Stock, ETP, ADR, REIT, ...) and market sector (Equity,
    #: Corp, Govt, ...), and its name for the security.
    security_type: Mapped[str | None] = mapped_column(Text)
    market_sector: Mapped[str | None] = mapped_column(Text)
    figi_name: Mapped[str | None] = mapped_column(Text)
    #: The company (by CIK) and the priced security the ticker belongs to, when they check out.
    issuer_id: Mapped[int | None] = mapped_column(ForeignKey("issuer.id", ondelete="SET NULL"))
    security_id: Mapped[int | None] = mapped_column(ForeignKey("security.id", ondelete="SET NULL"))
    #: openfigi | name (matched by name) | manual (an override)
    source: Mapped[str | None] = mapped_column(String(16))
    #: high | low (name matches, and tickers whose company could not be confirmed)
    confidence: Mapped[str | None] = mapped_column(String(8))
    #: Why it is mapped the way it is, or not at all.
    note: Mapped[str | None] = mapped_column(Text)
    #: What 13F filers called it in its latest quarter (the most common spelling).
    name: Mapped[str | None] = mapped_column(Text)
    title_of_class: Mapped[str | None] = mapped_column(Text)
    #: SEC's Official List of Section 13(f) Securities (DS-5), when it lists the CUSIP.
    list_name: Mapped[str | None] = mapped_column(Text)
    list_class: Mapped[str | None] = mapped_column(Text)
    #: Quarters it was held in (by report period).
    first_quarter: Mapped[date | None] = mapped_column(Date)
    last_quarter: Mapped[date | None] = mapped_column(Date)
    #: Dollar value held and number of managers holding it in ``last_quarter``.
    value: Mapped[int | None] = mapped_column(BigInteger)
    holders: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    attempted_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class CusipOverride(Base):
    """The operator's mapping for a CUSIP (ID-4): a ticker, a company, or "no listed
    security"."""

    __tablename__ = "cusip_override"

    cusip: Mapped[str] = mapped_column(Text, primary_key=True)
    ticker: Mapped[str | None] = mapped_column(String(16))
    #: The company, when the ticker alone doesn't say (or there is no ticker).
    issuer_cik: Mapped[str | None] = mapped_column(String(10))
    #: Not a listed security (a private fund, a bond): leave it unmapped.
    no_security: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
