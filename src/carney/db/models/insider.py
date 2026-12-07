"""Insider transactions and holdings from Forms 3, 4 and 5 (F4-1 to F4-5)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Index, SmallInteger, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk


class InsiderTxn(Base):
    """One row of a Form 3/4/5 table: a transaction or a holding.

    Rows are stored once per filing, not once per reporting owner, so a jointly filed
    transaction is never double-counted (F4-5); owners are linked through ``filing_owner``.
    """

    __tablename__ = "insider_txn"
    __table_args__ = (
        Index(None, "filing_id", "seq", unique=True),
        Index(None, "issuer_id", "txn_date"),
        Index(None, "issuer_id", "public_at", "id"),
        Index(None, "public_at", "id"),
        Index(None, "trade_type", "public_date"),
        # Rows failing a sanity check (NF-R3), counted on the status page.
        Index("ix_insider_txn_flagged", "id", postgresql_where=text("cardinality(flags) > 0")),
    )

    id: Mapped[int] = bigint_pk()
    filing_id: Mapped[int] = mapped_column(ForeignKey("filing.id", ondelete="CASCADE"))
    issuer_id: Mapped[int] = mapped_column(ForeignKey("issuer.id"))
    #: Copied from the filing for fast, date-ordered feeds.
    public_date: Mapped[date] = mapped_column(Date)
    #: When the filing became public: its EDGAR acceptance time, or the start of its public date
    #: (US Eastern) when that is unknown. Feeds are ordered by it; the order agrees with
    #: ``public_date``, since EDGAR dates a filing by when it was accepted.
    public_at: Mapped[datetime]
    seq: Mapped[int] = mapped_column(SmallInteger)
    is_derivative: Mapped[bool] = mapped_column(Boolean)
    is_holding: Mapped[bool] = mapped_column(Boolean)
    security_title: Mapped[str | None] = mapped_column(Text)
    txn_date: Mapped[date | None] = mapped_column(Date)
    deemed_execution_date: Mapped[date | None] = mapped_column(Date)
    txn_form_type: Mapped[str | None] = mapped_column(String(4))
    txn_code: Mapped[str | None] = mapped_column(String(2))
    equity_swap: Mapped[bool | None] = mapped_column(Boolean)
    #: E (early) | L (late)
    timeliness: Mapped[str | None] = mapped_column(String(1))
    shares: Mapped[Decimal | None]
    price: Mapped[Decimal | None]
    #: A (acquired) | D (disposed)
    acquired_disposed: Mapped[str | None] = mapped_column(String(1))
    #: shares * price for non-derivative transactions with a positive, plausible price.
    value: Mapped[Decimal | None]
    shares_owned_after: Mapped[Decimal | None]
    value_owned_after: Mapped[Decimal | None]
    #: D (direct) | I (indirect)
    direct_indirect: Mapped[str | None] = mapped_column(String(1))
    nature_of_ownership: Mapped[str | None] = mapped_column(Text)
    conversion_price: Mapped[Decimal | None]
    exercise_date: Mapped[date | None] = mapped_column(Date)
    expiration_date: Mapped[date | None] = mapped_column(Date)
    underlying_title: Mapped[str | None] = mapped_column(Text)
    underlying_shares: Mapped[Decimal | None]
    footnote_ids: Mapped[list[str]] = mapped_column(
        ARRAY(String(16)), server_default=text("'{}'::varchar[]")
    )
    #: Normalized trade type (F4-4); null for holdings.
    trade_type: Mapped[str | None] = mapped_column(String(24))
    #: Made under a Rule 10b5-1 plan (F4-3), and how we know: footnote | checkbox | remarks.
    is_10b5_1: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    plan_basis: Mapped[str | None] = mapped_column(String(16))
    #: Data quality flags (NF-R3), e.g. price_implausible; flagged prices give no ``value``.
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'::varchar[]")
    )
