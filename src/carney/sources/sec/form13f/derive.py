"""Quarter-over-quarter changes and the derived 13F tables (13F-2, 13F-5, NF-R2).

**Positions.** A manager's position in a quarter is the sum of its current report's rows for one
security and one kind (SH, PRN, CALL, PUT). A security is the group of CUSIPs linked to one priced
security (``T:<ticker>``: a CUSIP that changed with a reverse split stays one position), or else
one CUSIP (``C:<cusip>``). The same SQL builds the positions of every manager for the rebuild
and of one manager (fund page) or one company's CUSIPs (company page).

**Changes.** Previous shares are adjusted for splits with ex-dates after the previous quarter's
end, up to this quarter's end, unless holders' shares don't show the split (``split_unconfirmed``).
A split missing from the price data (or of a security without prices) is inferred when the median
holder's shares changed by a split ratio (``split_inferred``).
Then each position is

- ``first_report`` when the manager filed no holdings report for the quarter before,
- ``new``, ``added``, ``reduced`` or ``unchanged`` (within 0.1%, for cash in lieu of fractions),
- ``sold_out`` when held the quarter before and not now: only for managers that filed this
  quarter, so a late filer isn't taken for a seller.

**Units.** A filing whose implied prices are about 1000 times those of other filers of the same
CUSIPs (values in dollars when thousands were due, or the other way round) gets ``unit_fix`` and
the flag ``units``; its raw values are kept.

**Rebuild.** Quarters marked dirty (loads, unit fixes, mapping changes, new splits) are rebuilt
oldest first, each in one transaction under an advisory lock.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.orm import Session

from carney.db.models import ManagerQuarter13F, Quarter13F, SecurityQuarter13F
from carney.ingest.runs import Run
from carney.sources.sec.form13f.loader import next_quarter
from carney.sources.sec.form13f.model import quarter_end

logger = logging.getLogger(__name__)

LOCK_KEY = 13017
LONG = ("SH", "PRN")
NEW, ADDED, REDUCED, UNCHANGED, SOLD_OUT, FIRST_REPORT = (
    "new",
    "added",
    "reduced",
    "unchanged",
    "sold_out",
    "first_report",
)
CHANGES = (NEW, ADDED, REDUCED, UNCHANGED, SOLD_OUT, FIRST_REPORT)
#: Changes in shares within this share of the previous amount count as unchanged.
UNCHANGED_WITHIN = 0.001
UNITS_FLAG = "units"
SPLIT_UNCONFIRMED = "split_unconfirmed"
SPLIT_INFERRED = "split_inferred"
#: A filing is compared on CUSIPs held by at least this many filings ...
UNITS_MIN_PEERS = 5
#: ... and needs at least this many such rows to be judged.
UNITS_MIN_ROWS = 3
#: Median ratios to peers' implied prices taken as a units error.
UNITS_RATIO = (500.0, 2000.0)
#: A split is checked against holders that held in both quarters when there are this many.
SPLIT_MIN_HOLDERS = 3
#: Without a split in the price data, one is inferred when the median holder's shares changed by
#: a split ratio (within 2%) and at least this many holders held in both quarters.
INFER_MIN_HOLDERS = 10
INFER_WITHIN = 1.02
SPLIT_RATIOS = sorted(
    {float(n) for n in range(2, 51)} | {1 / n for n in range(2, 51)} | {1.5, 1 / 1.5, 1.25, 0.8}
)


def previous_quarter(quarter: date) -> date:
    """The end of the quarter before the one containing ``quarter``."""
    end = quarter_end(quarter)
    return date(end.year, end.month - 2, 1) - timedelta(days=1)


# --- positions -------------------------------------------------------------------------------

#: The current holdings reports (not notices) of the quarter and the one before, and their rows
#: summed per manager, security and kind. ``{reports}`` and ``{rows}`` take extra conditions.
_RAW_POSITIONS = """
reports AS (
    SELECT f.filing_id, f.manager_id, f.quarter, f.value_unit * f.unit_fix AS unit
    FROM filing_13f AS f
    JOIN filing AS g ON g.id = f.filing_id
    WHERE f.quarter IN (:quarter, :previous)
      AND g.superseded_by_id IS NULL
      AND f.report_type <> 'notice'
      AND f.row_count > 0
      {reports}
),
filed AS (
    SELECT DISTINCT manager_id, quarter FROM reports
),
held_rows AS (
    SELECT r.manager_id, r.quarter,
        CASE
            WHEN m.security_id IS NOT NULL THEN 'T:' || m.ticker
            WHEN h.cusip IS NOT NULL THEN 'C:' || h.cusip
            ELSE 'N:' || coalesce(upper(h.name), '')
        END AS position_key,
        coalesce(h.put_call, h.amount_type, 'SH') AS kind,
        h.cusip, h.name, m.security_id, h.amount, h.value * r.unit AS dollars
    FROM holding_13f AS h
    JOIN reports AS r ON r.filing_id = h.filing_id
    LEFT JOIN cusip_map AS m ON m.cusip = h.cusip
    WHERE h.quarter IN (:quarter, :previous)
      {rows}
),
pos AS (
    SELECT manager_id, quarter, position_key, kind,
        coalesce(sum(amount), 0)::float8 AS shares,
        coalesce(sum(dollars), 0)::float8 AS value,
        (array_agg(cusip ORDER BY dollars DESC NULLS LAST))[1] AS cusip,
        (array_agg(name ORDER BY dollars DESC NULLS LAST))[1] AS reported_name,
        max(security_id) AS security_id
    FROM held_rows
    GROUP BY manager_id, quarter, position_key, kind
),
paired AS (
    SELECT manager_id, position_key, kind,
        coalesce(c.cusip, p.cusip) AS cusip,
        coalesce(c.reported_name, p.reported_name) AS reported_name,
        coalesce(c.security_id, p.security_id) AS security_id,
        c.quarter IS NOT NULL AS held,
        p.quarter IS NOT NULL AS held_before,
        coalesce(c.shares, 0) AS shares,
        coalesce(c.value, 0) AS value,
        coalesce(p.shares, 0) AS prev_shares_raw,
        coalesce(p.value, 0) AS prev_value
    FROM (SELECT * FROM pos WHERE quarter = :quarter) AS c
    FULL JOIN (SELECT * FROM pos WHERE quarter = :previous) AS p
        USING (manager_id, position_key, kind)
),
raw AS (
    SELECT x.*, fp.manager_id IS NOT NULL AS has_previous
    FROM paired AS x
    JOIN filed AS fc ON fc.manager_id = x.manager_id AND fc.quarter = :quarter
    LEFT JOIN filed AS fp ON fp.manager_id = x.manager_id AND fp.quarter = :previous
)
"""

#: Changes from raw positions (``{raw}``) and the split factors applied (``{splits}``: rows of
#: position_key and factor).
_CHANGES = """
SELECT r.*,
    coalesce(s.factor, 1) AS split_factor,
    r.prev_shares_raw * coalesce(s.factor, 1) AS prev_shares,
    CASE
        WHEN NOT r.has_previous THEN 'first_report'
        WHEN NOT r.held_before THEN 'new'
        WHEN NOT r.held THEN 'sold_out'
        WHEN abs(r.shares - r.prev_shares_raw * coalesce(s.factor, 1))
            <= greatest(1, :within * r.prev_shares_raw * coalesce(s.factor, 1)) THEN 'unchanged'
        WHEN r.shares > r.prev_shares_raw * coalesce(s.factor, 1) THEN 'added'
        ELSE 'reduced'
    END AS change
FROM {raw} AS r
LEFT JOIN {splits} AS s ON s.position_key = r.position_key
"""

#: Dollar amounts bought and sold, at the position's implied price now (before, when sold out).
_TRADED = """
SELECT c.*,
    CASE
        WHEN c.change IN ('first_report', 'unchanged') THEN 0
        WHEN c.change = 'new' THEN c.value
        WHEN c.change = 'added' AND c.shares > 0
            THEN (c.shares - c.prev_shares) * c.value / c.shares
        ELSE 0
    END AS bought,
    CASE
        WHEN c.change IN ('first_report', 'unchanged') THEN 0
        WHEN c.change = 'sold_out' THEN c.prev_value
        -- Capped at what was held: a wrong share count or value in one report can't make a
        -- sale bigger than the position was (a purchase is capped by its price already).
        WHEN c.change = 'reduced' AND c.shares > 0
            THEN least((c.prev_shares - c.shares) * c.value / c.shares, c.prev_value)
        WHEN c.change = 'reduced' AND c.prev_shares > 0
            THEN (c.prev_shares - c.shares) * c.prev_value / c.prev_shares
        ELSE 0
    END AS sold
FROM ({changes}) AS c
"""

#: Split factors stored by the quarter's last rebuild, for page queries.
_STORED_SPLITS = """(
    SELECT DISTINCT position_key, split_factor AS factor
    FROM security_quarter_13f
    WHERE quarter = :quarter AND split_factor <> 1
)"""


def positions_query(*, manager: bool = False, cusips: bool = False) -> str:
    """SQL for positions with changes (see the module docstring), one row per position held
    this quarter or sold out since the last; parameters ``quarter``, ``previous``, ``within``,
    and ``manager_id`` or ``cusips`` (a text array) to filter. Columns: manager_id,
    position_key, kind, cusip, reported_name, security_id, held, held_before, shares, value,
    prev_shares_raw,
    prev_value, has_previous, split_factor, prev_shares, change, bought, sold."""
    raw = _RAW_POSITIONS.format(
        reports="AND f.manager_id = :manager_id" if manager else "",
        rows="AND h.cusip = ANY(CAST(:cusips AS text[]))" if cusips else "",
    )
    changes = _CHANGES.format(raw="raw", splits=_STORED_SPLITS)
    return f"WITH {raw} {_TRADED.format(changes=changes)}"


def position_params(quarter: date, **extra: Any) -> dict[str, Any]:
    return {
        "quarter": quarter,
        "previous": previous_quarter(quarter),
        "within": UNCHANGED_WITHIN,
        **extra,
    }


# --- units ------------------------------------------------------------------------------------

_UNITS = text(
    """
    WITH rows AS (
        SELECT h.filing_id, h.cusip, h.value::float8 * f.value_unit / h.amount AS price
        FROM holding_13f AS h
        JOIN filing_13f AS f ON f.filing_id = h.filing_id
        JOIN filing AS g ON g.id = h.filing_id
        WHERE h.quarter = :quarter AND f.quarter = :quarter
          AND g.superseded_by_id IS NULL AND f.report_type <> 'notice'
          AND h.amount_type = 'SH' AND h.put_call IS NULL
          AND h.value > 0 AND h.amount > 0 AND h.cusip IS NOT NULL
    ),
    peers AS (
        SELECT cusip, percentile_cont(0.5) WITHIN GROUP (ORDER BY price) AS price
        FROM rows
        GROUP BY cusip
        HAVING count(DISTINCT filing_id) >= :min_peers
    ),
    judged AS (
        SELECT r.filing_id,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY r.price / p.price) AS ratio
        FROM rows AS r
        JOIN peers AS p ON p.cusip = r.cusip
        GROUP BY r.filing_id
        HAVING count(*) >= :min_rows
    ),
    fixes AS (
        SELECT f.filing_id,
            CASE
                WHEN j.ratio BETWEEN :low AND :high THEN 0.001
                WHEN j.ratio BETWEEN 1 / :high AND 1 / :low THEN 1000
                ELSE 1
            END AS unit_fix
        FROM filing_13f AS f
        LEFT JOIN judged AS j ON j.filing_id = f.filing_id
        WHERE f.quarter = :quarter
    )
    UPDATE filing_13f AS f
    SET unit_fix = x.unit_fix,
        flags = CASE
            WHEN x.unit_fix = 1 THEN array_remove(f.flags, CAST(:flag AS varchar))
            ELSE array_append(array_remove(f.flags, CAST(:flag AS varchar)), :flag)
        END
    FROM fixes AS x
    WHERE x.filing_id = f.filing_id AND x.unit_fix IS DISTINCT FROM f.unit_fix
    RETURNING f.filing_id
    """
)


def check_units(session: Session, quarter: date) -> int:
    """Set ``unit_fix`` (and the ``units`` flag) on the quarter's filings from their implied
    prices against other filers'; returns how many filings changed. A filing too small to judge
    keeps a unit fix of 1."""
    changed = session.execute(
        _UNITS,
        {
            "quarter": quarter,
            "min_peers": UNITS_MIN_PEERS,
            "min_rows": UNITS_MIN_ROWS,
            "low": UNITS_RATIO[0],
            "high": UNITS_RATIO[1],
            "flag": UNITS_FLAG,
        },
    ).all()
    return len(changed)


# --- splits -----------------------------------------------------------------------------------

#: Splits with ex-dates in (previous quarter end, quarter end] of securities 13F CUSIPs link to.
_SPLITS = """
    SELECT s.ticker, a.security_id, a.date, a.value
    FROM corporate_action AS a
    JOIN security AS s ON s.id = a.security_id
    WHERE a.kind = 'split' AND a.value > 0 AND a.value <> 1
      AND a.date > :previous AND a.date <= :quarter
      AND a.security_id IN (SELECT security_id FROM cusip_map WHERE security_id IS NOT NULL)
"""


def _fingerprint(session: Session, quarter: date) -> str:
    return session.scalar(
        text(
            f"""
            SELECT md5(coalesce(string_agg(
                security_id || ':' || date || ':' || value, ',' ORDER BY security_id, date
            ), '')) FROM ({_SPLITS}) AS s
            """
        ),
        {"quarter": quarter, "previous": previous_quarter(quarter)},
    )


def mark_split_changes(session: Session) -> list[date]:
    """Mark quarters dirty whose splits changed since they were rebuilt (new splits from the
    price job); returns them."""
    rebuilt = session.execute(
        select(Quarter13F.quarter, Quarter13F.split_fingerprint).where(
            Quarter13F.rebuilt_at.is_not(None)
        )
    ).all()
    quarters = [q for q, stored in rebuilt if _fingerprint(session, q) != stored]
    if quarters:
        session.execute(
            update(Quarter13F)
            .where(Quarter13F.quarter.in_(quarters))
            .values(dirty_at=text("now()"))
        )
    return quarters


# --- rebuild ----------------------------------------------------------------------------------

_BUILD_RAW = "CREATE TEMP TABLE _raw ON COMMIT DROP AS WITH {raw} SELECT * FROM raw"

_BUILD_SPLITS = f"""
    CREATE TEMP TABLE _splits ON COMMIT DROP AS
    WITH found AS (
        SELECT 'T:' || ticker AS position_key,
            round(exp(sum(ln(value)))::numeric, 6)::float8 AS factor
        FROM ({_SPLITS}) AS s
        GROUP BY ticker
    ),
    observed AS (
        SELECT r.position_key,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY r.shares / r.prev_shares_raw) AS ratio,
            count(*) AS holders
        FROM _raw AS r
        WHERE r.held AND r.held_before AND r.kind = 'SH'
          AND r.shares > 0 AND r.prev_shares_raw > 0
        GROUP BY r.position_key
        HAVING count(*) >= :min_holders
    ),
    inferred AS (
        SELECT DISTINCT ON (o.position_key) o.position_key, c.ratio AS factor
        FROM observed AS o
        CROSS JOIN unnest(CAST(:ratios AS float8[])) AS c(ratio)
        WHERE o.holders >= :infer_min_holders
          AND abs(ln(o.ratio) - ln(c.ratio)) <= ln(:infer_within)
          AND o.position_key NOT IN (SELECT position_key FROM found)
        ORDER BY o.position_key, abs(ln(o.ratio) - ln(c.ratio))
    )
    SELECT f.position_key, f.factor AS found,
        CASE
            WHEN abs(ln(o.ratio) - ln(f.factor)) >= abs(ln(o.ratio)) THEN 1
            ELSE f.factor
        END AS factor,
        false AS inferred
    FROM found AS f
    LEFT JOIN observed AS o ON o.position_key = f.position_key
    UNION ALL
    SELECT position_key, NULL, factor, true FROM inferred
"""

_BUILD_CHANGES = "CREATE TEMP TABLE _changes ON COMMIT DROP AS {traded}"

_INSERT_MANAGERS = """
    INSERT INTO manager_quarter_13f (
        manager_id, quarter, filing_ids, first_public, last_public, reported_value, long_value,
        positions, options, top10_weight, has_previous, prev_long_value, bought, sold, turnover,
        new_positions, added, reduced, unchanged, sold_out, flags
    )
    WITH current AS (
        SELECT f.manager_id, f.filing_id, f.flags, g.public_date
        FROM filing_13f AS f
        JOIN filing AS g ON g.id = f.filing_id
        WHERE f.quarter = :quarter AND g.superseded_by_id IS NULL AND f.report_type <> 'notice'
    ),
    reports AS (
        SELECT manager_id,
            array_agg(filing_id ORDER BY public_date, filing_id) AS filing_ids,
            min(public_date) AS first_public, max(public_date) AS last_public
        FROM current
        GROUP BY manager_id
    ),
    report_flags AS (
        SELECT c.manager_id, array_agg(DISTINCT x ORDER BY x)::varchar[] AS flags
        FROM current AS c, unnest(c.flags) AS x
        GROUP BY c.manager_id
    ),
    ranked AS (
        SELECT c.*, row_number() OVER (
            PARTITION BY c.manager_id ORDER BY c.value DESC
        ) AS rank
        FROM _changes AS c
        WHERE c.held AND c.kind IN ('SH', 'PRN')
    ),
    top AS (
        SELECT manager_id, sum(value) AS top10 FROM ranked WHERE rank <= 10 GROUP BY manager_id
    ),
    totals AS (
        SELECT c.manager_id,
            bool_or(c.has_previous) AS has_previous,
            sum(c.value) FILTER (WHERE c.held) AS reported_value,
            sum(c.value) FILTER (WHERE c.held AND c.kind IN ('SH', 'PRN')) AS long_value,
            count(*) FILTER (WHERE c.held AND c.kind IN ('SH', 'PRN')) AS positions,
            count(*) FILTER (WHERE c.held AND c.kind IN ('CALL', 'PUT')) AS options,
            sum(c.prev_value) FILTER (WHERE c.held_before AND c.kind IN ('SH', 'PRN'))
                AS prev_long_value,
            sum(c.bought) FILTER (WHERE c.kind IN ('SH', 'PRN')) AS bought,
            sum(c.sold) FILTER (WHERE c.kind IN ('SH', 'PRN')) AS sold,
            count(*) FILTER (WHERE c.change = 'new' AND c.kind IN ('SH', 'PRN')) AS new_positions,
            count(*) FILTER (WHERE c.change = 'added' AND c.kind IN ('SH', 'PRN')) AS added,
            count(*) FILTER (WHERE c.change = 'reduced' AND c.kind IN ('SH', 'PRN')) AS reduced,
            count(*) FILTER (WHERE c.change = 'unchanged' AND c.kind IN ('SH', 'PRN'))
                AS unchanged,
            count(*) FILTER (WHERE c.change = 'sold_out' AND c.kind IN ('SH', 'PRN')) AS sold_out
        FROM _changes AS c
        GROUP BY c.manager_id
    ),
    previous AS (
        SELECT DISTINCT f.manager_id
        FROM filing_13f AS f
        JOIN filing AS g ON g.id = f.filing_id
        WHERE f.quarter = :previous AND g.superseded_by_id IS NULL
          AND f.report_type <> 'notice' AND f.row_count > 0
    )
    SELECT r.manager_id, :quarter, r.filing_ids, r.first_public, r.last_public,
        coalesce(t.reported_value, 0), coalesce(t.long_value, 0),
        coalesce(t.positions, 0), coalesce(t.options, 0),
        top.top10 / nullif(t.long_value, 0),
        p.manager_id IS NOT NULL,
        CASE WHEN p.manager_id IS NOT NULL THEN coalesce(t.prev_long_value, 0) END,
        CASE WHEN p.manager_id IS NOT NULL THEN coalesce(t.bought, 0) END,
        CASE WHEN p.manager_id IS NOT NULL THEN coalesce(t.sold, 0) END,
        CASE WHEN p.manager_id IS NOT NULL THEN
            least(coalesce(t.bought, 0), coalesce(t.sold, 0))
            / nullif((coalesce(t.long_value, 0) + coalesce(t.prev_long_value, 0)) / 2, 0)
        END,
        coalesce(t.new_positions, 0), coalesce(t.added, 0), coalesce(t.reduced, 0),
        coalesce(t.unchanged, 0), coalesce(t.sold_out, 0),
        coalesce(fl.flags, '{}'::varchar[])
    FROM reports AS r
    LEFT JOIN report_flags AS fl ON fl.manager_id = r.manager_id
    LEFT JOIN totals AS t ON t.manager_id = r.manager_id
    LEFT JOIN top ON top.manager_id = r.manager_id
    LEFT JOIN previous AS p ON p.manager_id = r.manager_id
"""

_INSERT_SECURITIES = """
    INSERT INTO security_quarter_13f (
        quarter, position_key, kind, cusip, issuer_id, security_id, ticker, name, holders,
        prev_holders, new_holders, added, reduced, unchanged, sold_out, first_report, shares,
        prev_shares, value, prev_value, bought, sold, split_factor, flags
    )
    WITH grouped AS (
        SELECT c.position_key, c.kind,
            (array_agg(c.cusip ORDER BY c.value DESC, c.prev_value DESC))[1] AS cusip,
            max(c.security_id) AS security_id,
            (array_agg(c.reported_name ORDER BY c.value DESC, c.prev_value DESC))[1]
                AS reported_name,
            count(*) FILTER (WHERE c.held) AS holders,
            count(*) FILTER (WHERE c.held_before AND c.has_previous) AS prev_holders,
            count(*) FILTER (WHERE c.change = 'new') AS new_holders,
            count(*) FILTER (WHERE c.change = 'added') AS added,
            count(*) FILTER (WHERE c.change = 'reduced') AS reduced,
            count(*) FILTER (WHERE c.change = 'unchanged') AS unchanged,
            count(*) FILTER (WHERE c.change = 'sold_out') AS sold_out,
            count(*) FILTER (WHERE c.change = 'first_report') AS first_report,
            coalesce(sum(c.shares) FILTER (WHERE c.held), 0) AS shares,
            coalesce(sum(c.prev_shares) FILTER (WHERE c.held_before AND c.has_previous), 0)
                AS prev_shares,
            coalesce(sum(c.value) FILTER (WHERE c.held), 0) AS value,
            coalesce(sum(c.prev_value) FILTER (WHERE c.held_before AND c.has_previous), 0)
                AS prev_value,
            coalesce(sum(c.bought), 0) AS bought,
            coalesce(sum(c.sold), 0) AS sold
        FROM _changes AS c
        GROUP BY c.position_key, c.kind
    )
    SELECT :quarter, g.position_key, g.kind, g.cusip, m.issuer_id, g.security_id,
        coalesce(s.ticker, m.ticker),
        coalesce(i.name, m.list_name, m.name, g.reported_name),
        g.holders, g.prev_holders, g.new_holders, g.added, g.reduced, g.unchanged, g.sold_out,
        g.first_report, g.shares, g.prev_shares, g.value, g.prev_value, g.bought, g.sold,
        coalesce(sp.factor, 1),
        CASE WHEN sp.inferred THEN ARRAY['split_inferred']::varchar[]
             WHEN sp.factor = 1 AND sp.found <> 1 THEN ARRAY['split_unconfirmed']::varchar[]
             ELSE '{}'::varchar[] END
    FROM grouped AS g
    LEFT JOIN cusip_map AS m ON m.cusip = g.cusip
    LEFT JOIN security AS s ON s.id = g.security_id
    LEFT JOIN issuer AS i ON i.id = coalesce(s.issuer_id, m.issuer_id)
    LEFT JOIN _splits AS sp ON sp.position_key = g.position_key
"""

_COUNTS = text(
    """
    SELECT count(DISTINCT f.manager_id) AS managers, count(*) AS filings,
        coalesce(sum(f.row_count), 0) AS holdings
    FROM filing_13f AS f
    JOIN filing AS g ON g.id = f.filing_id
    WHERE f.quarter = :quarter AND g.superseded_by_id IS NULL
    """
)


def rebuild_quarter(session: Session, quarter: date) -> dict[str, int]:
    """Check units, then rebuild the quarter's derived rows (in the caller's transaction).
    Returns counts for the run record."""
    started = session.scalar(text("SELECT now()"))
    params = position_params(
        quarter,
        min_holders=SPLIT_MIN_HOLDERS,
        infer_min_holders=INFER_MIN_HOLDERS,
        infer_within=INFER_WITHIN,
        ratios=SPLIT_RATIOS,
    )
    unit_fixes = check_units(session, quarter)
    if unit_fixes:
        # The next quarter's changes compare with this one's values.
        session.execute(
            update(Quarter13F)
            .where(Quarter13F.quarter == next_quarter(quarter))
            .values(dirty_at=text("now()"))
        )
    raw = _RAW_POSITIONS.format(reports="", rows="")
    session.execute(text("DROP TABLE IF EXISTS _raw, _splits, _changes"))
    session.execute(text(_BUILD_RAW.format(raw=raw)), params)
    session.execute(text("ANALYZE _raw"))
    session.execute(text(_BUILD_SPLITS), params)
    changes = _CHANGES.format(raw="_raw", splits="_splits")
    session.execute(text(_BUILD_CHANGES.format(traded=_TRADED.format(changes=changes))), params)
    session.execute(text("ANALYZE _changes"))
    session.execute(delete(ManagerQuarter13F).where(ManagerQuarter13F.quarter == quarter))
    session.execute(delete(SecurityQuarter13F).where(SecurityQuarter13F.quarter == quarter))
    managers = session.execute(text(_INSERT_MANAGERS), params).rowcount
    securities = session.execute(text(_INSERT_SECURITIES), params).rowcount
    counts = session.execute(_COUNTS, {"quarter": quarter}).one()
    splits = (
        session.scalar(text("SELECT count(*) FROM _splits WHERE factor <> 1 AND NOT inferred")) or 0
    )
    unconfirmed = session.scalar(text("SELECT count(*) FROM _splits WHERE factor <> found")) or 0
    inferred = session.scalar(text("SELECT count(*) FROM _splits WHERE inferred")) or 0
    session.execute(
        update(Quarter13F)
        .where(Quarter13F.quarter == quarter)
        .values(
            rebuilt_at=started,
            split_fingerprint=_fingerprint(session, quarter),
            managers=counts.managers,
            filings=counts.filings,
            holdings=counts.holdings,
        )
    )
    session.execute(text("DROP TABLE IF EXISTS _raw, _splits, _changes"))
    return {
        "quarters_rebuilt": 1,
        "manager_quarters": managers,
        "security_quarters": securities,
        "unit_fixes": unit_fixes,
        "splits_applied": splits,
        "splits_unconfirmed": unconfirmed,
        "splits_inferred": inferred,
    }


def dirty_quarters(session: Session) -> list[date]:
    return list(
        session.scalars(
            select(Quarter13F.quarter)
            .where(
                Quarter13F.dirty_at.is_not(None),
                Quarter13F.rebuilt_at.is_(None) | (Quarter13F.dirty_at > Quarter13F.rebuilt_at),
            )
            .order_by(Quarter13F.quarter)
        )
    )


class RebuildBusyError(RuntimeError):
    """Another process is rebuilding."""


def rebuild(
    sessions: Callable[[], Session],
    engine: Engine,
    run: Run,
    *,
    quarters: Sequence[date] | None = None,
    everything: bool = False,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Rebuild dirty quarters (or the given ones, or every quarter), oldest first; returns how
    many were rebuilt. Raises ``RebuildBusyError`` when another rebuild holds the lock."""
    with engine.connect() as lock:
        if not lock.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}):
            raise RebuildBusyError("another rebuild is running")
        try:
            return _rebuild(sessions, run, quarters=quarters, everything=everything, clock=clock)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
            lock.commit()


def _rebuild(
    sessions: Callable[[], Session],
    run: Run,
    *,
    quarters: Sequence[date] | None,
    everything: bool,
    clock: Callable[[], float],
) -> int:
    with sessions() as session:
        if quarters is None and not everything:
            marked = mark_split_changes(session)
            run.add(quarters_split_changed=len(marked))
            session.commit()
        if quarters is not None:
            todo = sorted({quarter_end(q) for q in quarters})
            existing = set(
                session.scalars(select(Quarter13F.quarter).where(Quarter13F.quarter.in_(todo)))
            )
            todo = [q for q in todo if q in existing]
        elif everything:
            todo = list(session.scalars(select(Quarter13F.quarter).order_by(Quarter13F.quarter)))
        else:
            todo = dirty_quarters(session)
    done = 0
    for quarter in todo:
        run.note(stage=f"rebuilding {quarter}")
        start = clock()
        with sessions() as session:
            counts = rebuild_quarter(session, quarter)
            session.commit()
        run.add(**counts)
        seconds = round(clock() - start, 1)
        logger.info("rebuilt 13F quarter %s in %.1f s: %s", quarter, seconds, counts)
        run.note(**{f"rebuild_seconds_{quarter}": seconds})
        run.heartbeat()
        done += 1
        # A unit fix marks the next quarter dirty; pick it up in this pass.
        if quarters is None and not everything:
            with sessions() as session:
                for q in dirty_quarters(session):
                    if q > quarter and q not in todo:
                        todo.append(q)
                todo.sort()
    return done
