"""Securities and their daily prices (PX-1 to PX-4).

Bars are stored as traded: prices and volume as they were on the day, not adjusted for later splits
or dividends. History therefore never changes when a split happens, and prices in filings can be
compared with them directly (NF-R3). Splits and dividends are kept in ``corporate_action``; split-
adjusted and total-return prices are derived from them (``adj_close`` is kept up to date).
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column, updated_at_column


class Security(Base):
    """Something with a price history. Phase 1: issuers' listed shares and benchmark funds."""

    __tablename__ = "security"
    __table_args__ = (Index(None, "issuer_id"),)

    id: Mapped[int] = bigint_pk()
    #: Symbol in SEC style (class separator "-", e.g. BRK-B); unique at any one time.
    ticker: Mapped[str] = mapped_column(String(16), unique=True)
    issuer_id: Mapped[int | None] = mapped_column(ForeignKey("issuer.id", ondelete="SET NULL"))
    name: Mapped[str | None] = mapped_column(Text)
    exchange: Mapped[str | None] = mapped_column(String(16))
    #: company_tickers (SEC's list of current tickers) | form345 (only seen in filings) | config
    ticker_source: Mapped[str] = mapped_column(String(24))
    #: In SEC's current list; listed securities are updated nightly.
    listed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    #: The issuer's main share class (the first of its tickers in SEC's list).
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = updated_at_column()


class PriceSeries(Base):
    """What is known about a security's price history: who supplied it and how it checks out."""

    __tablename__ = "price_series"

    security_id: Mapped[int] = mapped_column(
        ForeignKey("security.id", ondelete="CASCADE"), primary_key=True
    )
    #: ok | no_data (no provider has prices: PX-4) | failed (last attempt failed)
    status: Mapped[str] = mapped_column(String(16))
    #: Provider that supplied the latest bars (PX-3).
    provider: Mapped[str | None] = mapped_column(String(16))
    first_date: Mapped[date | None] = mapped_column(Date)
    last_date: Mapped[date | None] = mapped_column(Date)
    bars: Mapped[int] = mapped_column(Integer, server_default="0")
    flagged_bars: Mapped[int] = mapped_column(Integer, server_default="0")
    attempted_at: Mapped[datetime]
    succeeded_at: Mapped[datetime | None]
    #: Consecutive failed attempts.
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    #: Open-market trades in filings compared with the day's trading range (NF-R3), and how many
    #: fell outside it. Mostly outside means the prices are probably for another security.
    trades_checked: Mapped[int] = mapped_column(Integer, server_default="0")
    trades_off: Mapped[int] = mapped_column(Integer, server_default="0")
    mismatch: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class PriceBar(Base):
    """One trading day, as traded."""

    __tablename__ = "price_bar"
    __table_args__ = (
        # The status page counts flagged bars; they are few among tens of millions.
        Index(
            "ix_price_bar_flagged", "security_id", postgresql_where=text("cardinality(flags) > 0")
        ),
    )

    security_id: Mapped[int] = mapped_column(
        ForeignKey("security.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[float | None] = mapped_column(Double)
    high: Mapped[float | None] = mapped_column(Double)
    low: Mapped[float | None] = mapped_column(Double)
    close: Mapped[float] = mapped_column(Double)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    #: Close adjusted for every later split and dividend (total return).
    adj_close: Mapped[float] = mapped_column(Double)
    provider: Mapped[str] = mapped_column(String(16))
    #: Suspicious data (PX-3): nonpositive, inconsistent, jump, gap.
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), server_default=text("'{}'::varchar[]")
    )


class CorporateAction(Base):
    """A split or cash dividend, on its ex-date."""

    __tablename__ = "corporate_action"

    security_id: Mapped[int] = mapped_column(
        ForeignKey("security.id", ondelete="CASCADE"), primary_key=True
    )
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    #: split | dividend
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    #: split: new shares per old share (4.0 for 4-for-1); dividend: cash per share as paid.
    value: Mapped[float] = mapped_column(Double)
    provider: Mapped[str] = mapped_column(String(16))
