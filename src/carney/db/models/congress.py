"""Members of Congress (CG-7) and their trade reports (CG-1 to CG-8).

Members come from the public-domain congress-legislators project, keyed by their Bioguide ID.
A report's filer is matched to a member by chamber, state, district, name and term dates; a filer
that matches no one still gets a ``politician`` row (without a Bioguide ID), so no report is lost,
and the operator can link it to the right member later.
"""

from __future__ import annotations

from datetime import date, datetime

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
