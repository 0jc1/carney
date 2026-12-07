"""Disclosure filings from every source, and the EDGAR per-filing work queue."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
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
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column, updated_at_column


class Filing(Base):
    """One disclosure document. ``public_date`` is when it became public (ING-6): every analysis
    and backtest keys off it, never the trade or period date."""

    __tablename__ = "filing"
    __table_args__ = (
        UniqueConstraint("source", "accession"),
        Index(None, "issuer_id", "public_date"),
        Index(None, "public_date"),
        Index(None, "form_type", "public_date"),
        Index(None, "amends_filing_id"),
    )

    id: Mapped[int] = bigint_pk()
    #: sec | house | senate
    source: Mapped[str] = mapped_column(String(16))
    #: EDGAR accession number, or the source's document id.
    accession: Mapped[str] = mapped_column(String(32))
    form_type: Mapped[str] = mapped_column(String(16))
    issuer_id: Mapped[int | None] = mapped_column(ForeignKey("issuer.id"))
    period_of_report: Mapped[date | None] = mapped_column(Date)
    filed_date: Mapped[date] = mapped_column(Date)
    #: EDGAR acceptance time, when known (per-filing ingestion; bulk data sets lack it).
    accepted_at: Mapped[datetime | None]
    public_date: Mapped[date] = mapped_column(Date)
    date_of_orig_sub: Mapped[date | None] = mapped_column(Date)
    #: Amendment links (ING-8): an amendment points at the filing it amends; superseded filings
    #: point at the latest version, and views show only rows whose filing is not superseded.
    amends_filing_id: Mapped[int | None] = mapped_column(
        ForeignKey("filing.id", ondelete="SET NULL")
    )
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("filing.id", ondelete="SET NULL")
    )
    #: Ingestion path: edgar (per-filing document) | sec-form345 (quarterly data set)
    dataset: Mapped[str] = mapped_column(String(16))
    raw_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_document.id", ondelete="SET NULL")
    )
    #: Link to the original on the source site (UI-9).
    url: Mapped[str | None] = mapped_column(Text)
    parser_version: Mapped[str] = mapped_column(String(32))
    extra: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class FilingOwner(Base):
    """A reporting owner of an ownership filing, with their roles at the time (F4-1)."""

    __tablename__ = "filing_owner"
    __table_args__ = (Index(None, "filer_id"),)

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing.id", ondelete="CASCADE"), primary_key=True
    )
    filer_id: Mapped[int] = mapped_column(ForeignKey("filer.id"), primary_key=True)
    is_director: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_officer: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_ten_percent_owner: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_other: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    officer_title: Mapped[str | None] = mapped_column(Text)
    other_text: Mapped[str | None] = mapped_column(Text)


class SecIndexEntry(Base):
    """An EDGAR filing discovered from an index or feed, waiting to be fetched (ING-3, NF-R1).

    The accession number is the key, so rediscovering a filing never queues it twice.
    """

    __tablename__ = "sec_index_entry"
    __table_args__ = (
        Index(None, "status", "filed_date"),
        Index(None, "filed_date"),
    )

    accession: Mapped[str] = mapped_column(String(32), primary_key=True)
    form_type: Mapped[str] = mapped_column(String(16))
    filed_date: Mapped[date] = mapped_column(Date)
    cik: Mapped[str] = mapped_column(String(10))
    company_name: Mapped[str | None] = mapped_column(Text)
    #: daily-index | current-feed
    discovered_via: Mapped[str] = mapped_column(String(16))
    #: pending | done | failed | skipped
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    discovered_at: Mapped[datetime] = created_at_column()
    processed_at: Mapped[datetime | None]
