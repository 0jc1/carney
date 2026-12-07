"""Companies and filers, identified by SEC CIK (ID-3)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column, updated_at_column


class Issuer(Base):
    """A company whose securities are disclosed on. CIK is the primary identity across forms."""

    __tablename__ = "issuer"
    __table_args__ = (
        Index(None, "ticker"),
        Index(
            "ix_issuer_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[int] = bigint_pk()
    cik: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(Text)
    #: Public date of the filing the name was taken from: newer filings win.
    name_as_of: Mapped[date] = mapped_column(Date)
    #: Latest known trading symbol (see ``issuer_ticker`` for history).
    ticker: Mapped[str | None] = mapped_column(String(16))
    sic: Mapped[str | None] = mapped_column(String(4))
    sic_description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class IssuerTicker(Base):
    """Tickers an issuer has been reported under, with the dates they were seen (ID-2)."""

    __tablename__ = "issuer_ticker"
    __table_args__ = (Index(None, "ticker"),)

    issuer_id: Mapped[int] = mapped_column(
        ForeignKey("issuer.id", ondelete="CASCADE"), primary_key=True
    )
    ticker: Mapped[str] = mapped_column(String(16), primary_key=True)
    #: form345 (as reported in filings) | company_tickers (SEC's current mapping) | manual
    source: Mapped[str] = mapped_column(String(24), primary_key=True)
    first_seen: Mapped[date] = mapped_column(Date)
    last_seen: Mapped[date] = mapped_column(Date)


class Filer(Base):
    """A person or entity that files disclosures (e.g. a Form 4 reporting owner)."""

    __tablename__ = "filer"
    __table_args__ = (
        Index(
            "ix_filer_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[int] = bigint_pk()
    cik: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(Text)
    name_as_of: Mapped[date] = mapped_column(Date)
    #: person | entity (heuristic from the name)
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()
