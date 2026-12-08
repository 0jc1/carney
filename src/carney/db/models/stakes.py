"""Beneficial ownership stakes from Schedules 13D and 13G (13D-1 to 13D-3).

Each schedule is a row of ``filing`` (``issuer_id`` the subject company) plus a ``stake_13dg``
row. Its reporting persons' cover pages go to ``stake_13dg_person``. Filings by the same filer
about the same subject company form a chain (``chain_key``, ordered by ``seq``): an amendment is
a new point in the holder's history, not a correction, so nothing is superseded.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, Index, Integer, Numeric, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base


class Stake13DG(Base):
    """One Schedule 13D or 13G (or amendment): the group's stake as reported."""

    __tablename__ = "stake_13dg"
    __table_args__ = (
        Index(None, "chain_key", "seq"),
        Index(None, "issuer_id", "public_date"),
        Index(None, "filer_id", "public_date"),
        Index(None, "public_date"),
    )

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("filing.id", ondelete="CASCADE"), primary_key=True
    )
    issuer_id: Mapped[int] = mapped_column(ForeignKey("issuer.id"))
    #: The FILED BY filer, whose holding the chain follows; null when the header has none.
    filer_id: Mapped[int | None] = mapped_column(ForeignKey("filer.id"))
    #: Copied from the filing, for scans by date.
    public_date: Mapped[date] = mapped_column(Date)
    #: 13D (may seek to influence control) | 13G (passive)
    schedule: Mapped[str] = mapped_column(String(3))
    amendment_no: Mapped[int | None] = mapped_column(SmallInteger)
    cusip: Mapped[str | None] = mapped_column(String(9))
    class_title: Mapped[str | None] = mapped_column(Text)
    #: The date of the event that required the filing.
    event_date: Mapped[date | None] = mapped_column(Date)
    #: The group's stake: the largest any reporting person reports, not a sum.
    shares: Mapped[float | None] = mapped_column(Numeric(24, 4))
    percent: Mapped[float | None] = mapped_column(Numeric(9, 4))
    #: Item 4 of a 13D (purpose of the transaction), trimmed.
    purpose: Mapped[str | None] = mapped_column(Text)
    #: A 13G's rule: 13d-1(b), (c) or (d).
    rule: Mapped[str | None] = mapped_column(String(32))
    #: xml | text
    method: Mapped[str] = mapped_column(String(8))
    #: high | low | none: how sure the shares and percent are (NF-U3).
    confidence: Mapped[str] = mapped_column(String(8))
    #: "<filer CIK or accession>:<issuer CIK>": one holder's filings about one company.
    chain_key: Mapped[str] = mapped_column(String(48))
    #: Position in the chain, from 1, by public date, acceptance time and accession.
    seq: Mapped[int] = mapped_column(Integer, server_default="1")
    persons: Mapped[int] = mapped_column(SmallInteger, server_default="0")


class Stake13DGPerson(Base):
    """One reporting person's cover page of a 13D or 13G."""

    __tablename__ = "stake_13dg_person"

    filing_id: Mapped[int] = mapped_column(
        ForeignKey("stake_13dg.filing_id", ondelete="CASCADE"), primary_key=True
    )
    row_no: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    name: Mapped[str | None] = mapped_column(Text)
    cik: Mapped[str | None] = mapped_column(String(10))
    sole_voting: Mapped[float | None] = mapped_column(Numeric(24, 4))
    shared_voting: Mapped[float | None] = mapped_column(Numeric(24, 4))
    sole_dispositive: Mapped[float | None] = mapped_column(Numeric(24, 4))
    shared_dispositive: Mapped[float | None] = mapped_column(Numeric(24, 4))
    shares: Mapped[float | None] = mapped_column(Numeric(24, 4))
    percent: Mapped[float | None] = mapped_column(Numeric(9, 4))
    types: Mapped[str | None] = mapped_column(String(64))
