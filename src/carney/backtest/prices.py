"""Total-return prices for a run, and the trading calendar.

Prices are total-return adjusted (``price_bar.adj_close``; the open is scaled by the day's
``adj_close / close``), so holding a position through a split or a dividend needs no bookkeeping:
the dividend is reinvested in the position (BT-4). Adjusted prices are rescaled whenever a later
dividend or split arrives, but only their ratios are used, and those don't change.

The calendar is the first benchmark's trading days: there is no exchange calendar library, and a
broad ETF trades every day the market is open.

``PriceView`` is the only way the engine reads prices. It is pinned to the simulated day and
raises ``LookAheadError`` for any later one (NF-M3).
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from carney.analytics.returns import Day


class LookAheadError(RuntimeError):
    """A price after the simulated day was asked for."""


@dataclass(frozen=True)
class Bars:
    """One security's trading days in date order."""

    dates: np.ndarray  # datetime64[D]
    adj_open: np.ndarray  # float64, NaN when unknown
    adj_close: np.ndarray  # float64

    @classmethod
    def from_days(cls, days: Sequence[Day]) -> Bars:
        return cls(
            dates=np.array([d.date for d in days], dtype="datetime64[D]"),
            adj_open=np.array(
                [d.adj_open if d.adj_open is not None else np.nan for d in days], dtype=float
            ),
            adj_close=np.array([d.adj_close for d in days], dtype=float),
        )

    def __len__(self) -> int:
        return len(self.dates)


class PriceBook:
    """Every security's bars, aligned to the calendar on first use."""

    def __init__(self, bars: Mapping[int, Bars], calendar: Sequence[date]) -> None:
        self.bars = dict(bars)
        self.calendar = list(calendar)
        self._cal = np.array(self.calendar, dtype="datetime64[D]")
        #: Per security: index of the bar on or before each calendar day (-1: none), and whether
        #: that bar is on the day itself.
        self._aligned: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    def __contains__(self, security_id: object) -> bool:
        return security_id in self.bars and len(self.bars[security_id]) > 0

    def aligned(self, security_id: int) -> tuple[np.ndarray, np.ndarray]:
        found = self._aligned.get(security_id)
        if found is None:
            b = self.bars[security_id]
            at_or_before = np.searchsorted(b.dates, self._cal, side="right") - 1
            exact = np.zeros(len(self._cal), dtype=bool)
            ok = at_or_before >= 0
            exact[ok] = b.dates[at_or_before[ok]] == self._cal[ok]
            found = (at_or_before, exact)
            self._aligned[security_id] = found
        return found

    def view(self) -> PriceView:
        return PriceView(self)


class PriceView:
    """Prices as of the simulated day ``today`` (a calendar index), and no later."""

    def __init__(self, book: PriceBook) -> None:
        self.book = book
        self.today = 0

    def _check(self, t: int) -> None:
        if t > self.today:
            raise LookAheadError(
                f"price for {self.book.calendar[t]} asked on {self.book.calendar[self.today]}"
            )

    def open(self, security_id: int, t: int | None = None) -> float | None:
        """The total-return open on day ``t`` (default today), if the security traded then."""
        t = self.today if t is None else t
        self._check(t)
        if security_id not in self.book:
            return None
        i, exact = self.book.aligned(security_id)
        if not exact[t]:
            return None
        value = self.book.bars[security_id].adj_open[i[t]]
        return None if np.isnan(value) or value <= 0 else float(value)

    def close(self, security_id: int, t: int | None = None) -> float | None:
        """The total-return close on day ``t`` (default today), if the security traded then."""
        t = self.today if t is None else t
        self._check(t)
        if security_id not in self.book:
            return None
        i, exact = self.book.aligned(security_id)
        if not exact[t]:
            return None
        value = self.book.bars[security_id].adj_close[i[t]]
        return float(value) if value > 0 else None

    def last_close(self, security_id: int, t: int | None = None) -> tuple[float, date] | None:
        """The latest total-return close on or before day ``t`` (default today), and its date."""
        t = self.today if t is None else t
        self._check(t)
        if security_id not in self.book:
            return None
        i, _ = self.book.aligned(security_id)
        if i[t] < 0:
            return None
        bars = self.book.bars[security_id]
        return float(bars.adj_close[i[t]]), bars.dates[i[t]].astype(object)


def calendar_index(calendar: Sequence[date], day: date) -> int:
    """The first calendar day on or after ``day`` (``len(calendar)`` when past the end)."""
    return bisect.bisect_left(calendar, day)


_BARS = text(
    """
    SELECT security_id, date, open, close, adj_close
    FROM price_bar
    WHERE security_id = ANY(:ids) AND date BETWEEN :since AND :until
    ORDER BY security_id, date
    """
)


def load_bars(
    session: Session, security_ids: Iterable[int], since: date, until: date
) -> dict[int, Bars]:
    """Bars of each security between two dates (inclusive), in one query per 500 securities."""
    ids = sorted(set(security_ids))
    out: dict[int, Bars] = {}
    for chunk_start in range(0, len(ids), 500):
        chunk = ids[chunk_start : chunk_start + 500]
        rows = session.execute(_BARS, {"ids": chunk, "since": since, "until": until}).all()
        if not rows:
            continue
        sid = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        dates = np.array([r[1] for r in rows], dtype="datetime64[D]")
        opens = np.array([np.nan if r[2] is None else float(r[2]) for r in rows], dtype=float)
        closes = np.array([float(r[3]) for r in rows], dtype=float)
        adj = np.array([float(r[4]) for r in rows], dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            adj_open = np.where(closes > 0, opens * adj / closes, np.nan)
        bounds = np.flatnonzero(np.diff(sid)) + 1
        for lo, hi in zip(
            np.concatenate(([0], bounds)), np.concatenate((bounds, [len(sid)])), strict=True
        ):
            out[int(sid[lo])] = Bars(dates[lo:hi], adj_open[lo:hi], adj[lo:hi])
    return out
