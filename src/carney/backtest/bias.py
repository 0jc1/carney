"""The bias report (BT-8): what a run couldn't trade, and why, so results aren't read as cleaner
than the data allows.

Every decision item ends up entered, pending (public too late for the period) or skipped:

- for data reasons: the security couldn't be identified (``unresolved``), has no price history
  (``no_prices``), has prices that probably belong to another security (``price_mismatch``), or
  had no price near the entry date (``no_bar``);
- by the strategy's rules: every slot taken or no cash (``capacity``), or already held
  (``already_held``, its hold extended).

Counts are by item and by the dollars disclosed. Documents that failed to parse are listed by
source: their disclosures are missing from the run entirely. And a standing note: free price data
lacks most delisted securities, so results lean optimistic (PX-4, SRS Q-1).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from carney.backtest.engine import ENTERED, PENDING, SimResult
from carney.backtest.interface import (
    ALREADY_HELD,
    CAPACITY,
    NO_BAR,
    NO_PRICES,
    PRICE_MISMATCH,
    UNRESOLVED,
)

DATA_REASONS = (UNRESOLVED, NO_PRICES, PRICE_MISMATCH, NO_BAR)
RULE_REASONS = (CAPACITY, ALREADY_HELD)
ORDER = (ENTERED, *DATA_REASONS, *RULE_REASONS, PENDING)

SURVIVORSHIP = (
    "Free price data lacks most delisted securities (PX-4). Signals in companies that were later "
    "acquired or went bankrupt are mostly skipped for missing prices instead of being traded to "
    "their end, so results lean optimistic (survivorship bias)."
)
TOTAL_RETURN = (
    "Prices are total return: dividends are reinvested in the position, and splits change nothing."
)

_UNPARSED = text(
    """
    SELECT source, count(*)
    FROM parse_error
    WHERE resolved_at IS NULL
      AND source = ANY(:sources)
      -- Accession numbers carry the filing year: 0001234567-25-000123.
      AND document_key ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'
      AND 2000 + substring(document_key from 12 for 2)::int BETWEEN :first AND :last
    GROUP BY source
    """
)


#: Congress reports carney couldn't read (scans, failures) that nobody has entered rows for, by
#: chamber, filed in the run's period.
_CONGRESS_UNPARSED = text(
    """
    SELECT f.source, count(*)
    FROM congress_document d
    JOIN filing f ON f.id = d.filing_id
    WHERE d.parse_status IN ('unparsed', 'failed')
      AND f.source = ANY(:chambers)
      AND f.filed_date BETWEEN :start AND :end
      AND NOT EXISTS (
        SELECT 1 FROM congress_txn t WHERE t.filing_id = d.filing_id AND t.method = 'manual'
      )
    GROUP BY f.source
    """
)
#: Congress sources and the chamber their reports' filings carry.
_CONGRESS = {"congress-house": "house", "congress-senate": "senate"}


def unparsed(session: Session, sources: Iterable[str], start: date, end: date) -> dict[str, int]:
    """Unresolved fetch and parse failures of each source, filed in the run's years; for
    Congress, reports not read (scans, failures) and not entered by hand, filed in the period."""
    wanted = sorted(set(sources))
    if not wanted:
        return {}
    found: dict[str, int] = {}
    sec = [s for s in wanted if s not in _CONGRESS]
    if sec:
        found.update(
            session.execute(
                _UNPARSED, {"sources": sec, "first": start.year, "last": end.year}
            ).all()
        )
    chambers = {_CONGRESS[s]: s for s in wanted if s in _CONGRESS}
    if chambers:
        for chamber, n in session.execute(
            _CONGRESS_UNPARSED, {"chambers": list(chambers), "start": start, "end": end}
        ).all():
            found[chambers[chamber]] = n
    return {s: found.get(s, 0) for s in wanted}


def report(
    result: SimResult,
    *,
    on_missing_prices: str,
    unparsed_documents: dict[str, int],
    notes: Iterable[str] = (),
) -> dict[str, Any]:
    outcomes = {
        reason: {"count": o.count, "value": o.value}
        for reason in (*ORDER, *sorted(set(result.outcomes) - set(ORDER)))
        if (o := result.outcomes.get(reason)) is not None
    }
    count = sum(o["count"] for o in outcomes.values())
    value = sum(o["value"] for o in outcomes.values())
    skipped_count = sum(outcomes.get(r, {}).get("count", 0) for r in DATA_REASONS)
    skipped_value = sum(outcomes.get(r, {}).get("value", 0.0) for r in DATA_REASONS)
    return {
        "signals": {"count": count, "value": value},
        "outcomes": outcomes,
        "data_skipped": {
            "count": skipped_count,
            "value": skipped_value,
            "share": skipped_count / count if count else None,
            "value_share": skipped_value / value if value else None,
        },
        "exits": dict(result.exits),
        "on_missing_prices": on_missing_prices,
        "unparsed": unparsed_documents,
        "notes": [SURVIVORSHIP, TOTAL_RETURN, *dict.fromkeys(notes)],
    }
