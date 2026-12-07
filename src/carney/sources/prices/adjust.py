"""Adjusted prices and data checks, from bars as traded plus splits and dividends.

- Split-adjusted price: the price as traded divided by the ratios of every later split, so a
  series is continuous across splits (charts).
- Total-return close (``adj_close``): split-adjusted, and also scaled down before each ex-dividend
  date by ``1 - dividend / previous close`` (returns, backtests: BT-4). Same method as Yahoo's
  "Adj Close", so a buy-and-hold return is ``adj_close[exit] / adj_close[entry] - 1``.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from datetime import date

from carney.sources.prices.base import Action, Bar, split_factors

#: Calendar days between two bars beyond which the later one is flagged as following a gap. US
#: markets never close for more than four days in a row (a long weekend around a holiday).
GAP_DAYS = 6


def total_return_closes(
    dates: Sequence[date], closes: Sequence[float], actions: Sequence[Action]
) -> list[float]:
    """Total-return adjusted closes for bars as traded (``dates`` ascending)."""
    split = split_factors(list(dates), list(actions))
    adjusted = [close / f for close, f in zip(closes, split, strict=True)]
    # Dividend factors, applied to every bar before the ex-date.
    factors: list[tuple[date, float]] = []
    for action in actions:
        if action.kind != "dividend" or action.value <= 0:
            continue
        before = bisect.bisect_left(dates, action.date) - 1
        if before < 0 or adjusted[before] <= 0:
            continue
        ex_split = split_factors([action.date], list(actions))[0]
        factor = 1.0 - (action.value / ex_split) / adjusted[before]
        if 0.0 < factor < 1.0:  # a dividend at or above the price is bad data: ignore it
            factors.append((action.date, factor))
    if not factors:
        return adjusted
    factors.sort()
    result = []
    for d, value in zip(dates, adjusted, strict=True):
        product = 1.0
        for ex_date, factor in factors:
            if ex_date > d:
                product *= factor
        result.append(value * product)
    return result


def split_adjusted(bars: Sequence[Bar], actions: Sequence[Action]) -> list[Bar]:
    """Bars with prices divided, and volume multiplied, by the ratios of later splits."""
    factors = split_factors([b.date for b in bars], list(actions))
    out = []
    for bar, f in zip(bars, factors, strict=True):
        if f == 1.0:
            out.append(bar)
            continue
        out.append(
            Bar(
                date=bar.date,
                open=None if bar.open is None else bar.open / f,
                high=None if bar.high is None else bar.high / f,
                low=None if bar.low is None else bar.low / f,
                close=bar.close / f,
                volume=None if bar.volume is None else round(bar.volume * f),
            )
        )
    return out


def bar_flags(
    bars: Sequence[Bar],
    actions: Sequence[Action],
    *,
    jump_threshold: float,
    previous: Bar | None = None,
) -> list[list[str]]:
    """Suspicious-data flags for each bar (PX-3).

    - nonpositive: a price of zero or less;
    - inconsistent: high below low, or the close outside the day's range;
    - jump: a split-adjusted close-to-close move larger than ``jump_threshold``;
    - gap: more than ``GAP_DAYS`` calendar days since the previous bar.

    ``previous`` is the stored bar before ``bars``, so the first new bar is checked too.
    """
    series = ([previous] if previous is not None else []) + list(bars)
    adjusted = split_adjusted(series, actions)
    offset = 1 if previous is not None else 0
    result = []
    for i in range(offset, len(series)):
        bar, adj = series[i], adjusted[i]
        flags = []
        prices = [p for p in (bar.open, bar.high, bar.low, bar.close) if p is not None]
        if any(p <= 0 for p in prices):
            flags.append("nonpositive")
        if bar.high is not None and bar.low is not None:
            tolerance = 1e-6 * max(abs(bar.high), 1.0)
            if bar.high + tolerance < bar.low or not (
                bar.low - tolerance <= bar.close <= bar.high + tolerance
            ):
                flags.append("inconsistent")
        if i > 0:
            prior = adjusted[i - 1]
            if (
                prior.close > 0
                and adj.close > 0
                and abs(adj.close / prior.close - 1.0) > jump_threshold
            ):
                flags.append("jump")
            if (bar.date - series[i - 1].date).days > GAP_DAYS:
                flags.append("gap")
        result.append(flags)
    return result
