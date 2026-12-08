"""13F holdings as they were known on a day (BT-1 for 13F).

A manager's report for a quarter is the set of its filings that were current at the end of a
day: ``effective_from <= day < effective_to`` (``carney.sources.sec.form13f.amendments`` sets those
from filing dates), so a restatement filed later is invisible before it was filed, and a "new
holdings" amendment adds its rows from its own filing date. Holdings are long positions only
(shares and principal, not puts or calls: 13F-4), in dollars (``value * value_unit * unit_fix``),
grouped by security the way the derived tables do (``T:<ticker>`` for CUSIPs linked to a priced
security, else ``C:<cusip>``).

What isn't point-in-time: CUSIP-to-ticker mappings and unit corrections are today's. Run reports
say so.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

NOT_POINT_IN_TIME = (
    "13F holdings and filing dates are as known on each decision day, but CUSIP-to-ticker "
    "mappings and corrections of misreported units use today's knowledge."
)

#: Memory for the consensus counts' sorts and hashes (per operation, for this transaction only).
WORK_MEM = "64MB"


@dataclass(frozen=True)
class Position:
    key: str
    security_id: int | None
    ticker: str | None
    name: str | None
    dollars: float


@dataclass(frozen=True)
class FilingEvent:
    filing_id: int
    accession: str
    quarter: date
    filed: date
    accepted_at: datetime | None
    effective_from: date | None
    effective_to: date | None


@dataclass
class Timeline:
    """A manager's 13F holdings reports (not notices), in filing order."""

    manager_id: int
    filings: list[FilingEvent] = field(default_factory=list)

    def current(self, day: date) -> dict[date, frozenset[int]]:
        """The filings making up each quarter's report at the end of ``day``."""
        found: dict[date, set[int]] = defaultdict(set)
        for f in self.filings:
            if f.effective_from is None or f.effective_from > day:
                continue
            if f.effective_to is not None and f.effective_to <= day:
                continue
            found[f.quarter].add(f.filing_id)
        return {q: frozenset(ids) for q, ids in found.items()}

    def latest(self, day: date) -> tuple[date, frozenset[int]] | None:
        """The latest quarter with a report at the end of ``day``, and its filings."""
        current = self.current(day)
        if not current:
            return None
        quarter = max(current)
        return quarter, current[quarter]

    def changes(self, since: date, until: date) -> list[tuple[date, date, frozenset[int]]]:
        """When the latest report changed (a new quarter, or an amendment of the latest one):
        (day, quarter, filings). The first is the report already current the day before
        ``since``, dated that day. A late amendment of an older quarter changes nothing."""
        before = since - timedelta(days=1)
        last = self.latest(before)
        out = [(before, last[0], last[1])] if last is not None else []
        days = {f.effective_from for f in self.filings if f.effective_from} | {
            f.effective_to for f in self.filings if f.effective_to
        }
        for day in sorted(d for d in days if since <= d <= until):
            now = self.latest(day)
            if now is not None and now != last:
                out.append((day, now[0], now[1]))
            last = now
        return out

    def accepted(self, filing_ids: frozenset[int], day: date) -> datetime | None:
        """When the filings filed on ``day`` were accepted (the latest), if EDGAR said."""
        times = [
            f.accepted_at for f in self.filings if f.filing_id in filing_ids and f.filed == day
        ]
        if not times or any(t is None for t in times):
            return None
        return max(t for t in times if t is not None)

    def accessions(self, filing_ids: frozenset[int]) -> list[str]:
        return [f.accession for f in self.filings if f.filing_id in filing_ids]


_TIMELINE = text(
    """
    SELECT f.manager_id, f.filing_id, g.accession, f.quarter, g.filed_date, g.accepted_at,
        f.effective_from, f.effective_to
    FROM filing_13f AS f
    JOIN filing AS g ON g.id = f.filing_id
    WHERE f.manager_id = ANY(:managers) AND f.report_type <> 'notice' AND f.row_count > 0
    ORDER BY f.manager_id, g.filed_date, g.accession
    """
)


def timelines(session: Session, manager_ids: list[int]) -> dict[int, Timeline]:
    out = {m: Timeline(m) for m in manager_ids}
    for row in session.execute(_TIMELINE, {"managers": manager_ids}):
        out[row.manager_id].filings.append(
            FilingEvent(
                filing_id=row.filing_id,
                accession=row.accession,
                quarter=row.quarter,
                filed=row.filed_date,
                accepted_at=row.accepted_at,
                effective_from=row.effective_from,
                effective_to=row.effective_to,
            )
        )
    return out


#: Long positions of the given filings, summed by security.
_POSITIONS = text(
    """
    SELECT
        CASE
            WHEN m.security_id IS NOT NULL THEN 'T:' || m.ticker
            WHEN h.cusip IS NOT NULL THEN 'C:' || h.cusip
            ELSE 'N:' || coalesce(upper(h.name), '')
        END AS key,
        max(m.security_id) AS security_id,
        max(m.ticker) AS ticker,
        (array_agg(h.name ORDER BY h.value DESC NULLS LAST))[1] AS name,
        coalesce(sum(h.value * f.value_unit * f.unit_fix), 0)::float8 AS dollars
    FROM holding_13f AS h
    JOIN filing_13f AS f ON f.filing_id = h.filing_id
    LEFT JOIN cusip_map AS m ON m.cusip = h.cusip
    WHERE h.filing_id = ANY(:filings)
      AND h.put_call IS NULL
      AND coalesce(h.amount_type, 'SH') IN ('SH', 'PRN')
    GROUP BY 1
    HAVING coalesce(sum(h.value * f.value_unit * f.unit_fix), 0) > 0
    ORDER BY dollars DESC
    """
)


def positions(session: Session, filing_ids: frozenset[int]) -> list[Position]:
    """The long positions of a report made of these filings, largest first."""
    if not filing_ids:
        return []
    return [
        Position(r.key, r.security_id, r.ticker, r.name, r.dollars)
        for r in session.execute(_POSITIONS, {"filings": sorted(filing_ids)})
    ]


#: Candidates for a quarter's most widely held securities, and the floor: no other security
#: can have had more holders than ``floor`` on any day. Today's (derived) holder counts give the
#: ``limit`` most widely held; a security outside them can only have had more holders before
#: through filings since superseded, so those whose count today plus their superseded holders
#: reaches the floor are candidates too.
_CANDIDATES = text(
    """
    WITH top AS (
        SELECT s.security_id, s.cusip, s.holders
        FROM security_quarter_13f AS s
        WHERE s.quarter = :quarter AND s.kind = 'SH'
          AND (NOT :priced_only OR s.security_id IS NOT NULL)
        ORDER BY s.holders DESC, s.value DESC
        LIMIT :limit
    ),
    floor AS (
        SELECT CASE WHEN count(*) < :limit THEN 0 ELSE min(holders) END AS n,
            count(*) AS k
        FROM top
    ),
    sup AS (
        SELECT
            CASE WHEN m.security_id IS NOT NULL THEN 'T:' || m.ticker ELSE 'C:' || h.cusip END
                AS key,
            max(m.security_id) AS security_id,
            array_agg(DISTINCT h.cusip) AS cusips,
            count(DISTINCT f.manager_id) AS n
        FROM filing_13f AS f
        JOIN holding_13f AS h ON h.filing_id = f.filing_id AND h.quarter = :quarter
        LEFT JOIN cusip_map AS m ON m.cusip = h.cusip
        WHERE f.quarter = :quarter AND f.effective_to IS NOT NULL
          AND f.report_type <> 'notice' AND f.row_count > 0
          AND h.cusip IS NOT NULL AND h.put_call IS NULL
          AND (h.amount_type IS NULL OR h.amount_type = 'SH')
        GROUP BY 1
    ),
    extra AS (
        SELECT sup.security_id, unnest(sup.cusips) AS cusip
        FROM sup
        CROSS JOIN floor
        LEFT JOIN security_quarter_13f AS s
            ON s.quarter = :quarter AND s.kind = 'SH' AND s.position_key = sup.key
        WHERE coalesce(s.holders, 0) + sup.n >= floor.n
    ),
    picked AS (
        SELECT security_id, cusip FROM top
        UNION ALL
        SELECT security_id, cusip FROM extra
    ),
    cusips AS (
        SELECT cusip FROM picked WHERE cusip IS NOT NULL
        UNION
        SELECT m.cusip FROM picked AS p JOIN cusip_map AS m ON m.security_id = p.security_id
    )
    SELECT (SELECT array_agg(cusip) FROM cusips) AS cusips, floor.n AS floor, floor.k AS found
    FROM floor
    """
)

#: Holders of shares among the reports for a quarter current at the end of a day, by security.
_CONSENSUS = """
WITH reports AS (
    SELECT f.filing_id, f.manager_id, f.value_unit * f.unit_fix AS unit,
        f.value_sum * f.value_unit * f.unit_fix AS reported
    FROM filing_13f AS f
    WHERE f.quarter = :quarter
      AND f.report_type <> 'notice'
      AND f.row_count > 0
      AND f.effective_from <= :day
      AND (f.effective_to IS NULL OR f.effective_to > :day)
),
managers AS (
    SELECT manager_id FROM reports GROUP BY manager_id HAVING sum(reported) >= :min_aum
),
rows AS MATERIALIZED (
    -- Read by CUSIP first (the index), then matched to the reports.
    SELECT h.filing_id, h.cusip, h.name, h.value
    FROM holding_13f AS h
    WHERE h.quarter = :quarter
      AND h.cusip IS NOT NULL {cusips}
      AND h.put_call IS NULL
      AND (h.amount_type IS NULL OR h.amount_type = 'SH')
),
held AS (
    SELECT h.cusip, r.manager_id, max(h.name) AS name,
        sum(h.value * r.unit)::float8 AS dollars
    FROM rows AS h
    JOIN reports AS r ON r.filing_id = h.filing_id
    JOIN managers AS g ON g.manager_id = r.manager_id
    GROUP BY h.cusip, r.manager_id
),
keyed AS (
    SELECT
        CASE WHEN m.security_id IS NOT NULL THEN 'T:' || m.ticker ELSE 'C:' || h.cusip END
            AS key,
        h.manager_id, m.security_id, m.ticker, h.name, h.dollars
    FROM held AS h
    LEFT JOIN cusip_map AS m ON m.cusip = h.cusip
    WHERE NOT :priced_only OR m.security_id IS NOT NULL
),
per AS (
    SELECT key, manager_id, max(security_id) AS security_id, max(ticker) AS ticker,
        max(name) AS name, sum(dollars) AS dollars
    FROM keyed
    GROUP BY key, manager_id
)
SELECT key, max(security_id) AS security_id, max(ticker) AS ticker, max(name) AS name,
    count(*) AS holders, sum(dollars)::float8 AS dollars,
    (SELECT count(*) FROM managers) AS managers
FROM per
WHERE dollars > 0
GROUP BY key
ORDER BY holders DESC, dollars DESC, key
LIMIT :top
"""


@dataclass(frozen=True)
class Consensus:
    key: str
    security_id: int | None
    ticker: str | None
    name: str | None
    holders: int
    dollars: float


def candidates_for(top: int) -> int:
    """How many of today's most widely held securities to recount for a top ``top``."""
    return max(3 * top, top + 50)


def consensus(
    session: Session,
    quarter: date,
    day: date,
    *,
    top: int,
    min_aum: float = 0.0,
    priced_only: bool = False,
) -> tuple[list[Consensus], int]:
    """The ``top`` securities whose shares were held by the most managers among the reports for
    ``quarter`` public at the end of ``day`` (managers reporting at least ``min_aum`` in all),
    and how many managers that was.

    Counting every holding of a quarter takes seconds, so only candidates are counted as of
    ``day`` (see ``_CANDIDATES``): the answer is used when its last place had more holders than
    any other security could have had, and otherwise, or when the quarter isn't derived yet,
    every holding is counted.
    """
    # The counts sort and hash a few hundred thousand rows: in memory, it's twice as fast.
    before = session.scalar(text("SELECT current_setting('work_mem')"))
    session.execute(text("SELECT set_config('work_mem', :mem, true)"), {"mem": WORK_MEM})
    try:
        return _consensus(session, quarter, day, top=top, min_aum=min_aum, priced_only=priced_only)
    finally:
        session.execute(text("SELECT set_config('work_mem', :mem, true)"), {"mem": before})


def _consensus(
    session: Session,
    quarter: date,
    day: date,
    *,
    top: int,
    min_aum: float,
    priced_only: bool,
) -> tuple[list[Consensus], int]:
    params: dict[str, object] = {
        "quarter": quarter,
        "day": day,
        "top": top,
        "min_aum": min_aum,
        "priced_only": priced_only,
    }
    picked = session.execute(
        _CANDIDATES,
        {"quarter": quarter, "priced_only": priced_only, "limit": candidates_for(top)},
    ).one()
    if picked.found and picked.cusips:
        found, managers = _count(
            session,
            _CONSENSUS.format(cusips="AND h.cusip = ANY(CAST(:cusips AS text[]))"),
            {**params, "cusips": picked.cusips},
        )
        if picked.floor == 0 or (len(found) == top and found[-1].holders > picked.floor):
            return found, managers
    return _count(session, _CONSENSUS.format(cusips=""), params)


def _count(session: Session, sql: str, params: dict[str, object]) -> tuple[list[Consensus], int]:
    rows = session.execute(text(sql), params).all()
    managers = rows[0].managers if rows else 0
    return [
        Consensus(r.key, r.security_id, r.ticker, r.name, r.holders, r.dollars) for r in rows
    ], managers
