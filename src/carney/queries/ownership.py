"""A company's institutional ownership from 13F reports (UI-2): its securities' holders by
quarter, from the rebuilt ``security_quarter_13f``, and one quarter's holders with their changes,
from the same positions SQL the rebuild uses."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from carney.db.models import CusipMap, SecurityQuarter13F
from carney.sources.sec.form13f import derive

CSV_LIMIT = 100_000


def history(session: Session, issuer_id: int, kind: str = "SH") -> list[SecurityQuarter13F]:
    """Every quarter of every security of the company (one ``position_key`` each: a class of
    shares, or an unlinked CUSIP), oldest first."""
    return list(
        session.scalars(
            select(SecurityQuarter13F)
            .where(SecurityQuarter13F.issuer_id == issuer_id, SecurityQuarter13F.kind == kind)
            .order_by(SecurityQuarter13F.quarter, SecurityQuarter13F.position_key)
        )
    )


def cusips_of(session: Session, issuer_id: int) -> list[str]:
    """The CUSIPs mapped to the company (all of its securities)."""
    return list(session.scalars(select(CusipMap.cusip).where(CusipMap.issuer_id == issuer_id)))


class HolderSort(StrEnum):
    value = "value"
    shares = "shares"
    weight = "weight"
    change_shares = "change_shares"
    change_pct = "change_pct"
    prev_value = "prev_value"
    name = "name"


_SORT_SQL = {
    HolderSort.value: "h.value",
    HolderSort.shares: "h.shares",
    HolderSort.weight: "h.weight",
    HolderSort.change_shares: "h.change_shares",
    HolderSort.change_pct: "h.change_pct",
    HolderSort.prev_value: "h.prev_value",
    HolderSort.name: "lower(h.manager_name)",
}


@dataclass(frozen=True)
class Holder:
    manager_id: int
    manager_cik: str
    manager_name: str
    manager_kind: str
    cusip: str | None
    shares: float
    value: float
    #: Of the manager's long value (shares and principal).
    weight: float | None
    prev_shares: float
    prev_value: float
    change: str
    change_shares: float | None
    change_pct: float | None
    split_factor: float


def _holders_sql(where: Sequence[str], order: str, paged: bool) -> str:
    positions = derive.positions_query(cusips=True)
    return f"""
        WITH h AS (
            SELECT p.manager_id, f.cik AS manager_cik, f.name AS manager_name,
                f.kind AS manager_kind, p.cusip,
                p.shares, p.value, p.prev_shares, p.prev_value, p.change, p.split_factor,
                CASE WHEN p.kind IN ('SH', 'PRN') THEN p.value / nullif(mq.long_value, 0) END
                    AS weight,
                CASE WHEN p.change NOT IN ('first_report', 'new')
                    THEN p.shares - p.prev_shares END AS change_shares,
                CASE WHEN p.change NOT IN ('first_report', 'new') AND p.prev_shares > 0
                    THEN p.shares / p.prev_shares - 1 END AS change_pct
            FROM ({positions}) AS p
            JOIN filer AS f ON f.id = p.manager_id
            LEFT JOIN manager_quarter_13f AS mq
                ON mq.manager_id = p.manager_id AND mq.quarter = :quarter
            WHERE p.position_key = :key AND p.kind = :kind
        )
        SELECT h.*, count(*) OVER () AS total
        FROM h
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY {order}, h.manager_id
        {"OFFSET :offset LIMIT :limit" if paged else "LIMIT :limit"}
    """


def holders(
    session: Session,
    cusips: Sequence[str],
    key: str,
    kind: str,
    quarter: date,
    *,
    changes: Sequence[str] | None = None,
    q: str | None = None,
    sort: HolderSort = HolderSort.value,
    descending: bool = True,
    offset: int = 0,
    limit: int = 100,
    paged: bool = True,
) -> tuple[list[Holder], int]:
    """The managers holding one of the company's securities in a quarter, or that sold out of it
    since the last, with their changes; and how many match."""
    where: list[str] = []
    params: dict[str, Any] = derive.position_params(
        quarter, cusips=list(cusips), key=key, kind=kind, offset=offset, limit=limit
    )
    if changes:
        where.append("h.change = ANY(CAST(:changes AS text[]))")
        params["changes"] = list(changes)
    if q and q.strip():
        where.append("h.manager_name ILIKE :q")
        params["q"] = f"%{q.strip()}%"
    direction = "DESC NULLS LAST" if descending else "ASC NULLS LAST"
    order = f"{_SORT_SQL[sort]} {direction}"
    # Postgres can't estimate how many positions are one security's (it guesses one, not
    # thousands), and then joins them to the managers that filed by nested loop: 12 s for
    # Apple's 6,000 holders instead of 0.3 s. Hash joins only, for this transaction; and no JIT,
    # which the hash plan's cost would start and which takes longer than the query.
    session.execute(text("SET LOCAL enable_nestloop = off"))
    session.execute(text("SET LOCAL jit = off"))
    rows = session.execute(text(_holders_sql(where, order, paged)), params).mappings().all()
    if rows:
        total = rows[0]["total"]
    elif offset:
        first = (
            session.execute(
                text(_holders_sql(where, "h.value DESC", paged=True)),
                {**params, "offset": 0, "limit": 1},
            )
            .mappings()
            .first()
        )
        total = first["total"] if first else 0
    else:
        total = 0
    found = [
        Holder(**{k: v for k, v in row.items() if k in Holder.__dataclass_fields__}) for row in rows
    ]
    return found, total
