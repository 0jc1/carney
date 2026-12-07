"""Read queries behind the fund page (UI-4): a 13F manager's quarters, holdings with their
changes, position histories and sectors. Holdings come from the positions builder in
``form13f.derive``, so the page shows exactly what the rebuild counted."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from carney.db.models import (
    Filer,
    Filing,
    Filing13F,
    FilingOwner,
    ManagerQuarter13F,
    Quarter13F,
)
from carney.sources.identifiers.sic import UNCLASSIFIED, sector
from carney.sources.sec.form13f import derive

#: Holdings rows a CSV export holds at most.
CSV_LIMIT = 100_000


class Kind(StrEnum):
    """Which rows: long positions (shares and principal amounts), options, or one kind."""

    long = "long"
    options = "options"
    sh = "SH"
    prn = "PRN"
    call = "CALL"
    put = "PUT"


_KINDS = {
    Kind.long: ("SH", "PRN"),
    Kind.options: ("CALL", "PUT"),
    Kind.sh: ("SH",),
    Kind.prn: ("PRN",),
    Kind.call: ("CALL",),
    Kind.put: ("PUT",),
}


class HoldingSort(StrEnum):
    value = "value"
    weight = "weight"
    shares = "shares"
    change_shares = "change_shares"
    change_pct = "change_pct"
    prev_value = "prev_value"
    name = "name"
    ticker = "ticker"


_SORT_SQL = {
    HoldingSort.value: "h.value",
    HoldingSort.weight: "h.weight",
    HoldingSort.shares: "h.shares",
    HoldingSort.change_shares: "h.change_shares",
    HoldingSort.change_pct: "h.change_pct",
    HoldingSort.prev_value: "h.prev_value",
    HoldingSort.name: "lower(h.name)",
    HoldingSort.ticker: "h.ticker",
}


def find_manager(session: Session, cik: str) -> Filer | None:
    """A filer with 13F filings, by CIK (with or without leading zeros)."""
    cik = cik.strip()
    if not cik.isdigit() or len(cik) > 10:
        return None
    return session.scalar(
        select(Filer).where(
            Filer.cik == cik.zfill(10), exists().where(Filing13F.manager_id == Filer.id)
        )
    )


def has_insider_filings(session: Session, filer_id: int) -> bool:
    return bool(session.scalar(select(exists().where(FilingOwner.filer_id == filer_id))))


def is_manager(session: Session, filer_id: int) -> bool:
    return bool(session.scalar(select(exists().where(Filing13F.manager_id == filer_id))))


def quarters(session: Session, manager_id: int) -> list[ManagerQuarter13F]:
    """The manager's rebuilt quarters, newest first."""
    return list(
        session.scalars(
            select(ManagerQuarter13F)
            .where(ManagerQuarter13F.manager_id == manager_id)
            .order_by(ManagerQuarter13F.quarter.desc())
        )
    )


@dataclass(frozen=True)
class FilingInfo:
    filing: Filing
    form: Filing13F


def latest_filing(
    session: Session, manager_id: int, *, notices: bool | None = None
) -> FilingInfo | None:
    """The manager's latest 13F filing (only notices, or only reports, when asked)."""
    stmt = (
        select(Filing, Filing13F)
        .join(Filing13F, Filing13F.filing_id == Filing.id)
        .where(Filing13F.manager_id == manager_id)
    )
    if notices is True:
        stmt = stmt.where(Filing13F.report_type == "notice")
    elif notices is False:
        stmt = stmt.where(Filing13F.report_type != "notice")
    row = session.execute(
        stmt.order_by(Filing13F.quarter.desc(), Filing.public_date.desc(), Filing.id.desc()).limit(
            1
        )
    ).first()
    return FilingInfo(row[0], row[1]) if row else None


def quarter_filings(session: Session, manager_id: int, quarter: date) -> list[FilingInfo]:
    """Every 13F filing of the manager for the quarter (superseded ones too), oldest first."""
    rows = session.execute(
        select(Filing, Filing13F)
        .join(Filing13F, Filing13F.filing_id == Filing.id)
        .where(Filing13F.manager_id == manager_id, Filing13F.quarter == quarter)
        .order_by(Filing.filed_date, Filing.id)
    )
    return [FilingInfo(f, f13) for f, f13 in rows]


def rebuild_pending(session: Session, quarter: date) -> bool:
    """True when the quarter's derived rows are out of date (a rebuild is due)."""
    row = session.get(Quarter13F, quarter)
    return bool(
        row
        and row.dirty_at is not None
        and (row.rebuilt_at is None or row.dirty_at > row.rebuilt_at)
    )


@dataclass(frozen=True)
class Holding:
    position_key: str
    kind: str
    cusip: str | None
    ticker: str | None
    name: str | None
    title_of_class: str | None
    issuer_cik: str | None
    issuer_name: str | None
    shares: float
    value: float
    weight: float | None
    prev_shares: float
    prev_value: float
    change: str
    change_shares: float | None
    change_pct: float | None
    split_factor: float


def _holdings_sql(where: Sequence[str], order: str, paged: bool) -> str:
    positions = derive.positions_query(manager=True)
    return f"""
        WITH h AS (
            SELECT p.position_key, p.kind, p.cusip,
                coalesce(s.ticker, m.ticker) AS ticker,
                coalesce(i.name, m.list_name, m.name, p.reported_name) AS name,
                coalesce(m.title_of_class, m.list_class) AS title_of_class,
                i.cik AS issuer_cik, i.name AS issuer_name,
                p.shares, p.value, p.prev_shares, p.prev_value, p.change, p.split_factor,
                CASE WHEN p.kind IN ('SH', 'PRN') THEN p.value / nullif(mq.long_value, 0) END
                    AS weight,
                CASE WHEN p.change NOT IN ('first_report', 'new')
                    THEN p.shares - p.prev_shares END AS change_shares,
                CASE WHEN p.change NOT IN ('first_report', 'new') AND p.prev_shares > 0
                    THEN p.shares / p.prev_shares - 1 END AS change_pct
            FROM ({positions}) AS p
            LEFT JOIN cusip_map AS m ON m.cusip = p.cusip
            LEFT JOIN security AS s ON s.id = p.security_id
            LEFT JOIN issuer AS i ON i.id = coalesce(s.issuer_id, m.issuer_id)
            LEFT JOIN manager_quarter_13f AS mq
                ON mq.manager_id = :manager_id AND mq.quarter = :quarter
        )
        SELECT h.*, count(*) OVER () AS total
        FROM h
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY {order}, h.position_key, h.kind
        {"OFFSET :offset LIMIT :limit" if paged else "LIMIT :limit"}
    """


def holdings(
    session: Session,
    manager_id: int,
    quarter: date,
    *,
    kind: Kind | None = None,
    changes: Sequence[str] | None = None,
    q: str | None = None,
    sort: HoldingSort = HoldingSort.value,
    descending: bool = True,
    offset: int = 0,
    limit: int = 100,
    paged: bool = True,
) -> tuple[list[Holding], int]:
    """One quarter's positions of the manager with their changes (sold-out ones included, with
    no shares), and how many match."""
    where: list[str] = []
    params: dict[str, Any] = derive.position_params(
        quarter, manager_id=manager_id, offset=offset, limit=limit
    )
    if kind is not None:
        where.append("h.kind = ANY(CAST(:kinds AS text[]))")
        params["kinds"] = list(_KINDS[kind])
    if changes:
        where.append("h.change = ANY(CAST(:changes AS text[]))")
        params["changes"] = list(changes)
    if q and q.strip():
        where.append(
            "(h.name ILIKE :q OR h.ticker ILIKE :q OR h.cusip ILIKE :q OR h.issuer_name ILIKE :q)"
        )
        params["q"] = f"%{q.strip()}%"
    direction = "DESC NULLS LAST" if descending else "ASC NULLS LAST"
    order = f"{_SORT_SQL[sort]} {direction}"
    rows = session.execute(text(_holdings_sql(where, order, paged)), params).mappings().all()
    total = rows[0]["total"] if rows else _count_only(session, where, params)
    found = [
        Holding(**{k: v for k, v in row.items() if k in Holding.__dataclass_fields__})
        for row in rows
    ]
    return found, total


def _count_only(session: Session, where: list[str], params: dict[str, Any]) -> int:
    """The match count when the page asked for is past the end."""
    if params.get("offset", 0) == 0:
        return 0
    params = {**params, "offset": 0, "limit": 1}
    rows = session.execute(
        text(_holdings_sql(where, "h.value DESC", paged=True)), params
    ).mappings()
    first = rows.first()
    return first["total"] if first else 0


@dataclass(frozen=True)
class PositionPoint:
    quarter: date
    kind: str
    shares: float
    value: float


_POSITION_HISTORY = text(
    """
    SELECT f.quarter, coalesce(h.put_call, h.amount_type, 'SH') AS kind,
        coalesce(sum(h.amount), 0)::float8 AS shares,
        coalesce(sum(h.value * f.value_unit * f.unit_fix), 0)::float8 AS value
    FROM filing_13f AS f
    JOIN filing AS g ON g.id = f.filing_id
    JOIN holding_13f AS h ON h.filing_id = f.filing_id
    LEFT JOIN cusip_map AS m ON m.cusip = h.cusip
    WHERE f.manager_id = :manager_id AND g.superseded_by_id IS NULL
      AND f.report_type <> 'notice'
      AND CASE
            WHEN m.security_id IS NOT NULL THEN 'T:' || m.ticker
            WHEN h.cusip IS NOT NULL THEN 'C:' || h.cusip
            ELSE 'N:' || coalesce(upper(h.name), '')
          END = :key
    GROUP BY f.quarter, kind
    ORDER BY f.quarter, kind
    """
)


def position_history(session: Session, manager_id: int, key: str) -> list[PositionPoint]:
    """Shares and value of one position in every quarter the manager reported it, as reported
    (not adjusted for later splits)."""
    return [
        PositionPoint(row.quarter, row.kind, row.shares, row.value)
        for row in session.execute(_POSITION_HISTORY, {"manager_id": manager_id, "key": key})
    ]


@dataclass(frozen=True)
class Sector:
    name: str
    value: float
    positions: int
    weight: float | None


_SECTORS = text(
    f"""
    SELECT i.sic, sum(p.value) AS value, count(*) AS positions
    FROM ({derive.positions_query(manager=True)}) AS p
    LEFT JOIN cusip_map AS m ON m.cusip = p.cusip
    LEFT JOIN security AS s ON s.id = p.security_id
    LEFT JOIN issuer AS i ON i.id = coalesce(s.issuer_id, m.issuer_id)
    WHERE p.held AND p.kind IN ('SH', 'PRN')
    GROUP BY i.sic
    """
)


def sectors(session: Session, manager_id: int, quarter: date) -> list[Sector]:
    """Long value by SIC major group, largest first (unclassified last)."""
    totals: dict[str, list[float]] = {}
    for row in session.execute(_SECTORS, derive.position_params(quarter, manager_id=manager_id)):
        bucket = totals.setdefault(sector(row.sic), [0.0, 0])
        bucket[0] += float(row.value or 0)
        bucket[1] += int(row.positions)
    whole = sum(v for v, _ in totals.values())
    found = [
        Sector(name, value, int(count), value / whole if whole else None)
        for name, (value, count) in totals.items()
    ]
    return sorted(found, key=lambda s: (s.name == UNCLASSIFIED, -s.value))


def latest_quarter_of(session: Session, manager_id: int) -> date | None:
    return session.scalar(
        select(func.max(ManagerQuarter13F.quarter)).where(
            ManagerQuarter13F.manager_id == manager_id
        )
    )
