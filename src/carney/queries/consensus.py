"""The 13F consensus screener (AN-3, UI-7): what managers held most, bought and sold most on net,
and opened new positions in, per quarter, from ``security_quarter_13f``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from carney.db.models import ManagerQuarter13F
from carney.sources.identifiers.mapping import latest_complete_quarter
from carney.sources.sec.form13f.derive import previous_quarter

#: Days after a quarter's end by which 13F reports for it are due.
FILING_DEADLINE_DAYS = 45
CSV_LIMIT = 100_000


class View(StrEnum):
    #: Held by the most managers.
    held = "held"
    #: Largest net buying (bought minus sold, by managers that filed both quarters).
    bought = "bought"
    #: Largest net selling.
    sold = "sold"
    #: New positions opened by the most managers.
    new = "new"


_ORDER = {
    View.held: "s.holders DESC, s.value DESC",
    View.bought: "s.bought - s.sold DESC",
    View.sold: "s.sold - s.bought DESC",
    View.new: "s.new_holders DESC, s.bought DESC",
}

_WHERE = {
    View.held: "s.holders >= :min_holders",
    View.bought: "s.bought > s.sold AND s.holders >= :min_holders",
    View.sold: "s.sold > s.bought AND greatest(s.holders, s.prev_holders) >= :min_holders",
    View.new: "s.new_holders > 0 AND s.new_holders >= :min_holders",
}


@dataclass(frozen=True)
class Completeness:
    """How much of a quarter's 13F reports are in: reports are due 45 days after its end."""

    quarter: date
    deadline: date
    managers: int
    previous_managers: int
    #: The default quarter: past its deadline with reports in numbers.
    latest_complete: date | None
    #: Days since the quarter's end, as of today.
    days_since_end: int

    @property
    def past_deadline(self) -> bool:
        return self.days_since_end > FILING_DEADLINE_DAYS


def quarters(session: Session) -> list[date]:
    """Quarters with rebuilt summaries, newest first."""
    return list(
        session.scalars(
            select(ManagerQuarter13F.quarter)
            .group_by(ManagerQuarter13F.quarter)
            .order_by(ManagerQuarter13F.quarter.desc())
        )
    )


def default_quarter(session: Session, today: date) -> date | None:
    """The latest complete quarter that has summaries, else the latest one that has."""
    complete = latest_complete_quarter(session, today)
    available = quarters(session)
    if complete is not None and complete in available:
        return complete
    return available[0] if available else None


def completeness(session: Session, quarter: date, today: date) -> Completeness:
    def managers(q: date) -> int:
        return (
            session.scalar(
                select(func.count())
                .select_from(ManagerQuarter13F)
                .where(ManagerQuarter13F.quarter == q)
            )
            or 0
        )

    return Completeness(
        quarter=quarter,
        deadline=quarter + timedelta(days=FILING_DEADLINE_DAYS),
        managers=managers(quarter),
        previous_managers=managers(previous_quarter(quarter)),
        latest_complete=latest_complete_quarter(session, today),
        days_since_end=(today - quarter).days,
    )


def screen(
    session: Session,
    quarter: date,
    view: View,
    *,
    kind: str = "SH",
    min_holders: int = 1,
    offset: int = 0,
    limit: int = 100,
) -> tuple[list[dict[str, Any]], int]:
    """Securities of the quarter in the view's order, with the company's CIK; and how many
    match."""
    sql = f"""
        SELECT s.*, i.cik AS issuer_cik, count(*) OVER () AS total
        FROM security_quarter_13f AS s
        LEFT JOIN issuer AS i ON i.id = s.issuer_id
        WHERE s.quarter = :quarter AND s.kind = :kind AND {_WHERE[view]}
        ORDER BY {_ORDER[view]}, s.position_key
        OFFSET :offset LIMIT :limit
    """
    rows = (
        session.execute(
            text(sql),
            {
                "quarter": quarter,
                "kind": kind,
                "min_holders": min_holders,
                "offset": offset,
                "limit": limit,
            },
        )
        .mappings()
        .all()
    )
    total = rows[0]["total"] if rows else 0
    if not rows and offset:
        count = session.execute(
            text(
                f"SELECT count(*) FROM security_quarter_13f AS s WHERE s.quarter = :quarter "
                f"AND s.kind = :kind AND {_WHERE[view]}"
            ),
            {"quarter": quarter, "kind": kind, "min_holders": min_holders},
        ).scalar()
        total = count or 0
    return [dict(row) for row in rows], total


def manager_counts(session: Session) -> dict[date, int]:
    """Managers with a report, per quarter."""
    return dict(
        session.execute(
            select(ManagerQuarter13F.quarter, func.count()).group_by(ManagerQuarter13F.quarter)
        ).all()
    )
