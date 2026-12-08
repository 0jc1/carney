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


class ManagerQuarter13F(Base):
    """One manager's report for a quarter, summarized, with how it changed from the quarter
    before (13F-5). Rebuilt with the quarter (NF-R2); dollar values are corrected for units."""

    __tablename__ = "manager_quarter_13f"
    __table_args__ = (Index(None, "quarter", "long_value"),)

    manager_id: Mapped[int] = mapped_column(
        ForeignKey("filer.id", ondelete="CASCADE"), primary_key=True
    )
    quarter: Mapped[date] = mapped_column(Date, primary_key=True)
    #: The filings that make up the current report (original and amendments in effect).
    filing_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    #: Public dates of the first and the latest of those filings.
    first_public: Mapped[date] = mapped_column(Date)
    last_public: Mapped[date] = mapped_column(Date)
    #: Every row, options at their underlying's value.
    reported_value: Mapped[float] = mapped_column(Double, server_default="0")
    #: Shares and principal amounts (SH and PRN rows) only: what weights are computed from.
    long_value: Mapped[float] = mapped_column(Double, server_default="0")
    positions: Mapped[int] = mapped_column(Integer, server_default="0")
    options: Mapped[int] = mapped_column(Integer, server_default="0")
    #: Share of the long value in the 10 largest long positions.
    top10_weight: Mapped[float | None] = mapped_column(Double)
    #: The manager filed a holdings report for the quarter before; without one, positions
    #: are ``first_report`` and there are no changes.
    has_previous: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    prev_long_value: Mapped[float | None] = mapped_column(Double)
    #: Long positions bought and sold, at the manager's own implied prices.
    bought: Mapped[float | None] = mapped_column(Double)
    sold: Mapped[float | None] = mapped_column(Double)
    #: min(bought, sold) / average long value of the two quarters.
    turnover: Mapped[float | None] = mapped_column(Double)
    new_positions: Mapped[int] = mapped_column(Integer, server_default="0")
    added: Mapped[int] = mapped_column(Integer, server_default="0")
    reduced: Mapped[int] = mapped_column(Integer, server_default="0")
    unchanged: Mapped[int] = mapped_column(Integer, server_default="0")
    sold_out: Mapped[int] = mapped_column(Integer, server_default="0")
    #: The flags of the filings in the report.
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'::varchar[]")
    )


class SecurityQuarter13F(Base):
    """One security's holders in a quarter, by kind (SH, PRN, CALL, PUT), with how they changed
    (13F-5, AN-3). A security is the group of CUSIPs mapped to one priced security, or else one
    CUSIP (``position_key``). Identity columns are snapshots taken at the rebuild."""

    __tablename__ = "security_quarter_13f"
    __table_args__ = (
        Index(None, "issuer_id", "quarter"),
        Index(None, "quarter", "value"),
    )

    quarter: Mapped[date] = mapped_column(Date, primary_key=True)
    #: ``T:<ticker>`` for CUSIPs linked to a priced security, else ``C:<cusip>``.
    position_key: Mapped[str] = mapped_column(Text, primary_key=True)
    #: SH | PRN | CALL | PUT
    kind: Mapped[str] = mapped_column(String(4), primary_key=True)
    #: The group's most valuable CUSIP in the quarter.
    cusip: Mapped[str | None] = mapped_column(Text)
    issuer_id: Mapped[int | None] = mapped_column(ForeignKey("issuer.id", ondelete="SET NULL"))
    security_id: Mapped[int | None] = mapped_column(ForeignKey("security.id", ondelete="SET NULL"))
    ticker: Mapped[str | None] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(Text)
    #: Managers holding it, and those that held it the quarter before and filed both quarters.
    holders: Mapped[int] = mapped_column(Integer, server_default="0")
    prev_holders: Mapped[int] = mapped_column(Integer, server_default="0")
    new_holders: Mapped[int] = mapped_column(Integer, server_default="0")
    added: Mapped[int] = mapped_column(Integer, server_default="0")
    reduced: Mapped[int] = mapped_column(Integer, server_default="0")
    unchanged: Mapped[int] = mapped_column(Integer, server_default="0")
    sold_out: Mapped[int] = mapped_column(Integer, server_default="0")
    #: Holders whose previous quarter is unknown (no report), so their change is too.
    first_report: Mapped[int] = mapped_column(Integer, server_default="0")
    shares: Mapped[float] = mapped_column(Double, server_default="0")
    #: Shares the quarter before, adjusted for splits in between (by ``split_factor``).
    prev_shares: Mapped[float] = mapped_column(Double, server_default="0")
    value: Mapped[float] = mapped_column(Double, server_default="0")
    prev_value: Mapped[float] = mapped_column(Double, server_default="0")
    #: Bought and sold by holders that filed both quarters, at each one's implied price.
    bought: Mapped[float] = mapped_column(Double, server_default="0")
    sold: Mapped[float] = mapped_column(Double, server_default="0")
    #: New shares per old share applied to the previous quarter (1 when none or unconfirmed).
    split_factor: Mapped[float] = mapped_column(Double, server_default="1")
    #: split_unconfirmed: a split in the price data that holders' shares don't show;
    #: split_inferred: a split not in the price data, inferred from holders' shares.
    flags: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default=text("'{}'::varchar[]")
    )
