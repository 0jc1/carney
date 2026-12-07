"""Institutional holdings from Form 13F (13F-1 to 13F-4, 13F-6).

Each 13F filing is a row of ``filing`` (``issuer_id`` NULL, ``source`` "sec") plus a
``filing_13f`` row for its cover and summary pages. Its information table goes to
``holding_13f`` exactly as reported: values in the units the filing used, CUSIPs as filed
(normalized), puts and calls as separate rows. Dollar values are ``value * value_unit *
unit_fix`` of the filing.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    Double,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base


class Filing13F(Base):
    """The cover and summary pages of a 13F filing, and how it fits with its amendments."""

    __tablename__ = "filing_13f"
    __table_args__ = (
        Index(None, "manager_id", "quarter"),
        Index(None, "quarter", "report_type"),
    )

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing.id", ondelete="CASCADE"), primary_key=True
    )
    #: The institutional investment manager filing the report.
    manager_id: Mapped[int] = mapped_column(ForeignKey("filer.id"))
    #: The calendar quarter end the report is for (its period of report).
    quarter: Mapped[date] = mapped_column(Date)
    #: holdings | notice (13F-NT: holdings reported by other managers) | combination
    report_type: Mapped[str] = mapped_column(String(16))
    is_amendment: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    amendment_no: Mapped[int | None] = mapped_column(SmallInteger)
    #: As filed: restatement | new_holdings (null when the filing does not say).
    amendment_type: Mapped[str | None] = mapped_column(String(16))
    #: How the filing was applied: original | restatement | new_holdings. May differ from
    #: ``amendment_type`` when that was missing or contradicted by the rows (flag
    #: ``amendment_type_guessed``). Null for notices.
    effective_type: Mapped[str | None] = mapped_column(String(16))
    #: Public dates during which this filing's holdings were part of the manager's current
    #: report for the quarter; ``effective_to`` is null while they still are.
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    #: Summary page as reported.
    entry_total: Mapped[int | None] = mapped_column(Integer)
    value_total: Mapped[int | None] = mapped_column(BigInteger)
    confidential_omitted: Mapped[bool | None] = mapped_column(Boolean)
    other_included_count: Mapped[int | None] = mapped_column(Integer)
    #: Other managers included in this report (summary page): [{seq, cik, file_number, name}].
    included_managers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    #: Other managers reporting for this manager (cover page of notices and combination
    #: reports): [{cik, file_number, name}].
    other_managers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    file_number: Mapped[str | None] = mapped_column(String(32))
    crd_number: Mapped[str | None] = mapped_column(String(32))
    sec_file_number: Mapped[str | None] = mapped_column(String(32))
    #: Dollars per unit of ``holding_13f.value``: 1000 for filings made before 2023-01-03
    #: (values were reported in thousands), else 1.
    value_unit: Mapped[int] = mapped_column(Integer)
    #: Correction for a filing whose values are about 1000 times off its peers' (flag ``units``):
    #: 1, 1000 or 0.001.
    unit_fix: Mapped[float] = mapped_column(Double, server_default=text("1"))
    #: From the stored rows: how many, and the sum of ``value`` (in ``value_unit``).
    row_count: Mapped[int] = mapped_column(Integer, server_default="0")
    value_sum: Mapped[int] = mapped_column(BigInteger, server_default="0")
    #: Data quality flags (NF-R3): total_mismatch, count_mismatch, missing_table, units,
    #: amendment_type_guessed, partial_restatement, orphan_amendment, empty_restatement,
    #: refiled.
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'::varchar[]")
    )


class Holding13F(Base):
    """One row of a 13F information table, as reported."""

    __tablename__ = "holding_13f"
    __table_args__ = (
        Index(None, "cusip", "quarter"),
        Index("ix_holding_13f_quarter_brin", "quarter", postgresql_using="brin"),
    )

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing_13f.filing_id", ondelete="CASCADE"), primary_key=True
    )
    #: Position in the information table, from 1.
    row_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Copied from the filing, for scans by quarter.
    quarter: Mapped[date] = mapped_column(Date)
    #: Upper-cased and check-digit validated or repaired (see ``identifiers.cusip``).
    cusip: Mapped[str | None] = mapped_column(Text)
    #: The CUSIP as filed, when it differs from ``cusip``.
    cusip_reported: Mapped[str | None] = mapped_column(Text)
    figi: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str | None] = mapped_column(Text)
    title_of_class: Mapped[str | None] = mapped_column(Text)
    #: Market value in the filing's units (``filing_13f.value_unit``).
    value: Mapped[int | None] = mapped_column(BigInteger)
    #: Shares, or principal amount for PRN rows.
    amount: Mapped[int | None] = mapped_column(BigInteger)
    #: SH | PRN
    amount_type: Mapped[str | None] = mapped_column(String(3))
    #: PUT | CALL (the row is an option position; ``value`` is the underlying's)
    put_call: Mapped[str | None] = mapped_column(String(4))
    #: SOLE | DFND | OTR
    discretion: Mapped[str | None] = mapped_column(String(4))
    #: Sequence numbers of included managers, as reported (e.g. "1,3").
    other_managers: Mapped[str | None] = mapped_column(Text)
    voting_sole: Mapped[int | None] = mapped_column(BigInteger)
    voting_shared: Mapped[int | None] = mapped_column(BigInteger)
    voting_none: Mapped[int | None] = mapped_column(BigInteger)
    #: Row problems (NF-R3), null when there are none: cusip_repaired, cusip_invalid,
    #: cusip_missing, bad_value, bad_amount, fraction, bad_code, bad_voting, bad_figi.
    flags: Mapped[list[str] | None] = mapped_column(ARRAY(String(24)))


class Quarter13F(Base):
    """Per-quarter bookkeeping for the derived 13F tables (NF-R2)."""

    __tablename__ = "quarter_13f"

    quarter: Mapped[date] = mapped_column(Date, primary_key=True)
    #: Set when filings, unit fixes or CUSIP mappings for the quarter (or the one before it)
    #: change; the quarter needs rebuilding while ``dirty_at`` is after ``rebuilt_at``.
    dirty_at: Mapped[datetime | None]
    rebuilt_at: Mapped[datetime | None]
    #: When the quarter's filings last changed, and when its CUSIPs were last collected into
    #: ``cusip_map`` (they are collected again while ``loaded_at`` is later).
    loaded_at: Mapped[datetime | None]
    cusips_at: Mapped[datetime | None]
    #: Fingerprint of the splits the last rebuild used (new splits make a quarter dirty).
    split_fingerprint: Mapped[str | None] = mapped_column(String(64))
    managers: Mapped[int] = mapped_column(Integer, server_default="0")
    filings: Mapped[int] = mapped_column(Integer, server_default="0")
    holdings: Mapped[int] = mapped_column(BigInteger, server_default="0")
