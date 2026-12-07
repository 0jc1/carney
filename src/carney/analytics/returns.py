"""Returns after a disclosure, from the first price a reader of the filing could have traded at.

- **Entry:** the first open after the filing became public (BT-1). With an EDGAR acceptance time,
  that is the same day's open if the filing was accepted before 9:30 ET, else the next trading
  day's. Without one (the quarterly data sets carry only a date), the first open after the public
  date, since the filing may have come in after the close.
- **Exit:** the close of the ``h``-th trading day counting the entry day, so a 5-day return covers
  five sessions of the security's own trading.
- **Prices:** total return (splits and dividends): the entry open is scaled by the day's
  ``adj_close / close`` so it is on the same footing as the adjusted closes.
- **Excess:** the security's return minus the benchmark's over the same entry and exit days.

Nothing here touches the database, so backtests (phase 3) and event studies (AN-5) can share it.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from carney.sources.prices.adjust import GAP_DAYS
from carney.sources.sec.edgar import EASTERN

#: Trading days after entry (AN-5's defaults).
HORIZONS = (5, 20, 60, 120)
MARKET_OPEN = time(9, 30)


@dataclass(frozen=True)
class Day:
    """One trading day of a security, as traded (``open``, ``close``) and total-return adjusted
    (``adj_close``)."""

    date: date
    open: float | None
    close: float
    adj_close: float

    @property
    def adj_open(self) -> float | None:
        if self.open is None or self.close <= 0:
            return None
        return self.open * self.adj_close / self.close


class Series:
    """A security's trading days in date order, searchable by date."""

    def __init__(self, days: Sequence[Day]) -> None:
        self.days = list(days)
        self.dates = [d.date for d in self.days]

    def __len__(self) -> int:
        return len(self.days)

    @property
    def last_date(self) -> date | None:
        return self.dates[-1] if self.dates else None

    def first_on_or_after(self, day: date) -> int:
        return bisect.bisect_left(self.dates, day)

    def on(self, day: date) -> Day | None:
        i = bisect.bisect_left(self.dates, day)
        return self.days[i] if i < len(self.days) and self.dates[i] == day else None

    def on_or_before(self, day: date) -> Day | None:
        i = bisect.bisect_right(self.dates, day) - 1
        return self.days[i] if i >= 0 else None


def earliest_entry(public_date: date, accepted_at: datetime | None) -> date:
    """The first day whose opening price came after the filing was public."""
    if accepted_at is None:
        return public_date + timedelta(days=1)
    local = accepted_at.astimezone(EASTERN)
    return local.date() if local.time() < MARKET_OPEN else local.date() + timedelta(days=1)


@dataclass(frozen=True)
class HorizonReturn:
    days: int
    #: ok | pending (not that many trading days yet) | ended (the price series stops first) |
    #: no_prices (no entry price)
    status: str
    exit_date: date | None = None
    ret: float | None = None
    benchmark: float | None = None
    excess: float | None = None


@dataclass(frozen=True)
class EventReturns:
    #: ok | pending (no trading day since) | no_prices (none at or soon after entry)
    status: str
    entry_date: date | None = None
    #: The opening price as traded, for display.
    entry_price: float | None = None
    horizons: tuple[HorizonReturn, ...] = ()


def no_prices(horizons: Sequence[int] = HORIZONS) -> EventReturns:
    return EventReturns(
        status="no_prices", horizons=tuple(HorizonReturn(h, "no_prices") for h in horizons)
    )


def forward_returns(
    series: Series,
    entry_from: date,
    *,
    benchmark: Series | None = None,
    market_last: date | None = None,
    horizons: Sequence[int] = HORIZONS,
) -> EventReturns:
    """Returns from the first open on or after ``entry_from``.

    ``market_last`` is the latest trading day carney has prices for (the benchmark's last bar):
    a series that stops well before it has ended (delisted, or no longer fetched), and horizons
    past its end are ``ended`` rather than ``pending``.
    """
    market_last = market_last or (benchmark.last_date if benchmark else None)
    last = series.last_date
    current = last is not None and (market_last is None or (market_last - last).days <= GAP_DAYS)
    i = series.first_on_or_after(entry_from)
    if i >= len(series):
        status = "pending" if current else "no_prices"
        return EventReturns(
            status=status, horizons=tuple(HorizonReturn(h, status) for h in horizons)
        )
    entry = series.days[i]
    # A first bar long after the disclosure means the security wasn't trading (or we have no
    # prices for the period): no price a reader could have had.
    if (entry.date - entry_from).days > GAP_DAYS or entry.adj_open is None or entry.adj_open <= 0:
        return no_prices(horizons)
    bench_entry = benchmark.on(entry.date) if benchmark else None
    bench_open = bench_entry.adj_open if bench_entry else None

    results = []
    for h in horizons:
        j = i + h - 1
        if j >= len(series):
            results.append(HorizonReturn(h, "pending" if current else "ended"))
            continue
        exit_ = series.days[j]
        ret = exit_.adj_close / entry.adj_open - 1
        bench_ret = None
        if benchmark and bench_open:
            bench_exit = benchmark.on_or_before(exit_.date)
            if bench_exit is not None and bench_exit.date >= entry.date:
                bench_ret = bench_exit.adj_close / bench_open - 1
        results.append(
            HorizonReturn(
                h,
                "ok",
                exit_date=exit_.date,
                ret=ret,
                benchmark=bench_ret,
                excess=None if bench_ret is None else ret - bench_ret,
            )
        )
    return EventReturns(
        status="ok", entry_date=entry.date, entry_price=entry.open, horizons=tuple(results)
    )


@dataclass(frozen=True)
class Stats:
    """Summary of a set of returns (AN-5)."""

    count: int
    mean: float | None
    median: float | None
    #: Standard error of the mean (sample standard deviation / sqrt(n)); needs two or more.
    stderr: float | None
    #: Share of returns above zero.
    positive: float | None


def summarize(values: Sequence[float]) -> Stats:
    n = len(values)
    if n == 0:
        return Stats(0, None, None, None, None)
    return Stats(
        count=n,
        mean=statistics.fmean(values),
        median=statistics.median(values),
        stderr=statistics.stdev(values) / math.sqrt(n) if n > 1 else None,
        positive=sum(v > 0 for v in values) / n,
    )
