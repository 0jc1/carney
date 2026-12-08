"""The backtest report (BT-5) for the whole period, the training period and the holdout (BT-6).

Each period is measured from the last value before it: the holdout from the last training day,
so the two periods chain into the whole. Definitions (NF-U2):

- **Total return** and **CAGR**: from the period's starting value to its last, compounded per
  calendar year (365.25 days).
- **Volatility**: standard deviation of daily returns, times sqrt(252).
- **Sharpe**: mean daily return over the cash rate, over the standard deviation, times sqrt(252).
- **Sortino**: the same over the downside deviation (daily returns below the cash rate only).
- **Max drawdown**: the deepest fall from a running peak, with the peak's and trough's dates.
- **Beta** and **alpha**: daily returns regressed on the first benchmark's; alpha is annualized
  (times 252), over the cash rate.
- **Turnover**: dollars bought and sold, halved, over the average equity, per year.
- **Trades** closed in the period (by exit date), their **hit rate** (share with a positive
  return, costs in) and average return; trades opened in the period.
- **Exposure**: the average share of equity invested.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from carney.backtest.engine import EquityPoint, RoundTrip

TRADING_DAYS = 252
FULL, TRAIN, HOLDOUT = "full", "train", "holdout"


def _num(x: float | np.floating | None) -> float | None:
    if x is None:
        return None
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else x


@dataclass(frozen=True)
class Window:
    """Values ``base`` (the value before the period) to ``last`` (inclusive) of a curve."""

    base: int
    last: int


def _returns(values: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        return values[1:] / values[:-1] - 1


def curve_stats(
    dates: Sequence[date], values: np.ndarray, window: Window, cash_rate: float
) -> dict[str, Any]:
    """Return, risk and drawdown of one curve over a window. Days without a value (NaN, a
    benchmark before its first price) are left out."""
    v = values[window.base : window.last + 1]
    d = list(dates[window.base : window.last + 1])
    ok = ~np.isnan(v)
    v = v[ok]
    d = [x for x, keep in zip(d, ok, strict=True) if keep]
    out: dict[str, Any] = {
        "start": d[0].isoformat() if d else None,
        "end": d[-1].isoformat() if d else None,
        "total_return": None,
        "cagr": None,
        "volatility": None,
        "sharpe": None,
        "sortino": None,
        "max_drawdown": None,
        "drawdown_peak": None,
        "drawdown_trough": None,
    }
    if len(v) < 2 or v[0] <= 0:
        return out
    total = v[-1] / v[0] - 1
    years = (d[-1] - d[0]).days / 365.25
    out["total_return"] = _num(total)
    out["cagr"] = _num((1 + total) ** (1 / years) - 1) if years > 0 and total > -1 else None
    r = _returns(v)
    rf = (1 + cash_rate) ** (1 / TRADING_DAYS) - 1
    if len(r) >= 2:
        sd = float(np.std(r, ddof=1))
        out["volatility"] = _num(sd * math.sqrt(TRADING_DAYS))
        if sd > 0:
            out["sharpe"] = _num(np.mean(r - rf) / sd * math.sqrt(TRADING_DAYS))
        downside = math.sqrt(float(np.mean(np.minimum(r - rf, 0) ** 2)))
        if downside > 0:
            out["sortino"] = _num(np.mean(r - rf) / downside * math.sqrt(TRADING_DAYS))
    peaks = np.maximum.accumulate(v)
    drawdown = v / peaks - 1
    trough = int(np.argmin(drawdown))
    out["max_drawdown"] = _num(drawdown[trough])
    if drawdown[trough] < 0:
        peak = int(np.argmax(v[: trough + 1]))
        out["drawdown_peak"] = d[peak].isoformat()
        out["drawdown_trough"] = d[trough].isoformat()
    return out


def beta_alpha(
    strategy: np.ndarray, benchmark: np.ndarray, window: Window, cash_rate: float
) -> tuple[float | None, float | None]:
    s = strategy[window.base : window.last + 1]
    b = benchmark[window.base : window.last + 1]
    rs, rb = _returns(s), _returns(b)
    ok = ~(np.isnan(rs) | np.isnan(rb))
    rs, rb = rs[ok], rb[ok]
    if len(rs) < 3:
        return None, None
    var = float(np.var(rb, ddof=1))
    if var == 0:
        return None, None
    beta = float(np.cov(rs, rb, ddof=1)[0, 1]) / var
    rf = (1 + cash_rate) ** (1 / TRADING_DAYS) - 1
    alpha = (float(np.mean(rs - rf)) - beta * float(np.mean(rb - rf))) * TRADING_DAYS
    return _num(beta), _num(alpha)


def windows(dates: Sequence[date], holdout_from: date | None) -> dict[str, Window | None]:
    """The whole period and, with a split, training (up to the day before ``holdout_from``) and
    holdout (from the last training day's value)."""
    last = len(dates) - 1
    out: dict[str, Window | None] = {FULL: Window(0, last), TRAIN: None, HOLDOUT: None}
    if holdout_from is None or last < 1:
        return out
    split = next((i for i, d in enumerate(dates) if d >= holdout_from), None)
    if split is None or split == 0:
        return out
    out[TRAIN] = Window(0, split - 1)
    out[HOLDOUT] = Window(split - 1, last)
    return out


def period_report(
    dates: Sequence[date],
    equity: Sequence[EquityPoint],
    benchmarks: Mapping[str, np.ndarray],
    trades: Sequence[RoundTrip],
    window: Window,
    *,
    cash_rate: float,
) -> dict[str, Any]:
    values = np.array([p.equity for p in equity], dtype=float)
    report = curve_stats(dates, values, window, cash_rate)
    first = next(iter(benchmarks), None)
    report["benchmark"] = first
    report["beta"], report["alpha"] = (
        beta_alpha(values, benchmarks[first], window, cash_rate) if first else (None, None)
    )
    report["benchmarks"] = {
        name: {
            k: v
            for k, v in curve_stats(dates, curve, window, cash_rate).items()
            if k in ("total_return", "cagr", "volatility", "sharpe", "max_drawdown")
        }
        for name, curve in benchmarks.items()
    }
    bench_total = report["benchmarks"][first]["total_return"] if first else None
    report["excess_return"] = (
        _num(report["total_return"] - bench_total)
        if report["total_return"] is not None and bench_total is not None
        else None
    )
    days = equity[window.base + 1 : window.last + 1]
    start_day, end_day = dates[window.base], dates[window.last]
    years = (end_day - start_day).days / 365.25
    average = float(np.mean(values[window.base : window.last + 1]))
    traded = sum(p.traded for p in days)
    if window.base == 0:
        traded += equity[0].traded  # the first day's purchases belong to the period
    report["turnover"] = _num(traded / 2 / average / years) if years > 0 and average > 0 else None
    report["exposure"] = _num(np.mean([p.exposure for p in days])) if days else None

    def in_period(day: date | None) -> bool:
        if day is None:
            return False
        return (start_day <= day if window.base == 0 else start_day < day) and day <= end_day

    closed = [t for t in trades if in_period(t.exit_date)]
    returns = [t.ret for t in closed if t.ret is not None]
    report["trades"] = len(closed)
    report["trades_opened"] = sum(1 for t in trades if in_period(t.entry_date))
    report["hit_rate"] = _num(sum(r > 0 for r in returns) / len(returns)) if returns else None
    report["average_trade"] = _num(float(np.mean(returns))) if returns else None
    return report


def yearly(dates: Sequence[date], curves: Mapping[str, np.ndarray]) -> list[dict[str, Any]]:
    """Each calendar year's return of each curve, from its last value of the year before (or its
    first value)."""
    years = sorted({d.year for d in dates})
    out = []
    for year in years:
        row: dict[str, Any] = {"year": year}
        idx = [i for i, d in enumerate(dates) if d.year == year]
        before = idx[0] - 1
        for name, values in curves.items():
            last = next((values[i] for i in reversed(idx) if not np.isnan(values[i])), None)
            start = values[before] if before >= 0 and not np.isnan(values[before]) else None
            if start is None:
                start = next((values[i] for i in idx if not np.isnan(values[i])), None)
            row[name] = _num(last / start - 1) if last is not None and start else None
        out.append(row)
    return out


def report(
    dates: Sequence[date],
    equity: Sequence[EquityPoint],
    benchmarks: Mapping[str, Sequence[float | None]],
    trades: Sequence[RoundTrip],
    *,
    holdout_from: date | None,
    cash_rate: float,
    as_held: Sequence[EquityPoint] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The run's metrics per period and its year-by-year table."""
    bench = {
        name: np.array([np.nan if v is None else v for v in values], dtype=float)
        for name, values in benchmarks.items()
    }
    periods = {
        name: None
        if window is None
        else period_report(dates, equity, bench, trades, window, cash_rate=cash_rate)
        for name, window in windows(dates, holdout_from).items()
    }
    curves = {"strategy": np.array([p.equity for p in equity], dtype=float)}
    held = None
    if as_held is not None and as_held:
        held_values = np.array([p.equity for p in as_held], dtype=float)
        curves["as_held"] = held_values
        held = {
            name: None if window is None else curve_stats(dates, held_values, window, cash_rate)
            for name, window in windows(dates, holdout_from).items()
        }
    curves.update(bench)
    metrics = {
        "benchmark": next(iter(bench), None),
        "holdout_from": holdout_from.isoformat() if holdout_from else None,
        "periods": periods,
        "as_held": held,
    }
    return metrics, yearly(dates, curves)
