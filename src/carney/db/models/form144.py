"""Form 144 notices of proposed sales (144-1) and the Form 4 sales that followed them (144-2).

Each notice is a row of ``filing`` (``issuer_id`` the issuer) plus a ``notice_144`` row. An
amendment (144/A) corrects its original: the original is superseded, as for Form 4. Open-market
sales on Form 4 by the same person in the same company, from a few days before the notice to the
end of Rule 144's three-month window, are linked to it in ``notice_144_match``; whether a sale
followed (matched, partial, none yet, expired) is worked out from those links and today's date.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import Date, ForeignKey, Index, Numeric, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base


class Notice144(Base):
    __tablename__ = "notice_144"
    __table_args__ = (
        Index(None, "issuer_id", "public_date"),
        Index(None, "seller_filer_id", "public_date"),
        Index(None, "public_date"),
    )

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing.id", ondelete="CASCADE"), primary_key=True
    )
    issuer_id: Mapped[int] = mapped_column(ForeignKey("issuer.id"))
    #: The seller, by CIK (the header's reporting owner); null when the notice gives none.
    seller_filer_id: Mapped[int | None] = mapped_column(ForeignKey("filer.id"))
    #: As named in the notice.
    seller_name: Mapped[str | None] = mapped_column(Text)
    #: As filed: Director, Officer, 10% Securityholder...
    relationships: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    #: Copied from the filing, for scans by date.
    public_date: Mapped[date] = mapped_column(Date)
    class_title: Mapped[str | None] = mapped_column(Text)
    #: Totals over the classes to be sold.
    shares: Mapped[float | None] = mapped_column(Numeric(24, 4))
    value: Mapped[float | None] = mapped_column(Numeric(24, 2))
    #: The earliest approximate sale date given.
    approx_sale_date: Mapped[date | None] = mapped_column(Date)
    broker: Mapped[str | None] = mapped_column(Text)
    exchange: Mapped[str | None] = mapped_column(Text)
    #: Each class to be sold, as filed: [{class, broker, shares, value, outstanding, date,
    #: exchange}].
    lines: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    #: Sales in the past three months (Table 3), as filed.
    sold_past_3_months: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    plan_adoption_date: Mapped[date | None] = mapped_column(Date)
    notice_date: Mapped[date | None] = mapped_column(Date)
    #: Form 4 sales may count from this day to ``window_end`` (144-2).
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)


class Notice144Match(Base):
    """A Form 4 open-market sale counted against a notice."""

    __tablename__ = "notice_144_match"
    __table_args__ = (Index(None, "txn_id", unique=True),)

    notice_filing_id: Mapped[int] = mapped_column(
        ForeignKey("notice_144.filing_id", ondelete="CASCADE"), primary_key=True
    )
    txn_id: Mapped[int] = mapped_column(
        ForeignKey("insider_txn.id", ondelete="CASCADE"), primary_key=True
    )
    #: cik: the Form 4 owner is the notice's seller by CIK; name: by name, within the issuer
    #: (lower confidence).
    method: Mapped[str] = mapped_column(String(8))
    #: Shares counted against the notice (a sale larger than the notice's rest counts in part).
    shares: Mapped[float] = mapped_column(Numeric(24, 4))
