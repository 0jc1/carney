"""The backtest report (BT-5, BT-6) on hand-computed curves."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest

from carney.backtest.engine import EquityPoint, RoundTrip
from carney.backtest.metrics import (
    Window,
    beta_alpha,
    curve_stats,
    report,
    windows,
    yearly,
)
from tests.backtest_support import MONDAY, weekdays


def points(dates, values, *, exposure=1.0, traded=None) -> list[EquityPoint]:
    traded = traded or {}
    return [
        EquityPoint(d, v, v * (1 - exposure), exposure, traded.get(i, 0.0))
        for i, (d, v) in enumerate(zip(dates, values, strict=True))
    ]


def trip(entry: date, exit_: date | None, ret: float) -> RoundTrip:
    return RoundTrip(1, "X", None, entry, exit_, 100.0, 100.0 * (1 + ret), "hold", 5)


def test_a_flat_curve() -> None:
    dates = weekdays(MONDAY, 10)
    stats = curve_stats(dates, np.full(10, 100.0), Window(0, 9), 0.0)
    assert stats["total_return"] == 0
    assert stats["volatility"] == 0
    assert stats["sharpe"] is None
    assert stats["sortino"] is None
    assert stats["max_drawdown"] == 0
    assert stats["drawdown_peak"] is None


def test_drawdown_with_its_dates() -> None:
    dates = weekdays(MONDAY, 5)
    stats = curve_stats(dates, np.array([100, 120, 90, 110, 130.0]), Window(0, 4), 0.0)
    assert stats["max_drawdown"] == pytest.approx(-0.25)
    assert stats["drawdown_peak"] == dates[1].isoformat()
    assert stats["drawdown_trough"] == dates[2].isoformat()
    assert stats["total_return"] == pytest.approx(0.3)


def test_cagr_is_per_calendar_year() -> None:
    dates = [date(2020, 1, 1), date(2020, 1, 1) + timedelta(days=round(2 * 365.25))]
    stats = curve_stats(dates, np.array([100.0, 121.0]), Window(0, 1), 0.0)
    assert stats["cagr"] == pytest.approx(0.1, rel=1e-3)


def test_volatility_sharpe_and_sortino() -> None:
    dates = weekdays(MONDAY, 5)
    values = np.array([100, 101, 99.99, 101.9898, 100.97])
    r = values[1:] / values[:-1] - 1
    stats = curve_stats(dates, values, Window(0, 4), 0.0)
    sd = np.std(r, ddof=1)
    assert stats["volatility"] == pytest.approx(sd * math.sqrt(252))
    assert stats["sharpe"] == pytest.approx(np.mean(r) / sd * math.sqrt(252))
    downside = math.sqrt(np.mean(np.minimum(r, 0) ** 2))
    assert stats["sortino"] == pytest.approx(np.mean(r) / downside * math.sqrt(252))


def test_the_cash_rate_lowers_sharpe() -> None:
    dates = weekdays(MONDAY, 30)
    values = 100 * np.cumprod(1 + np.tile([0.01, -0.005], 15))
    plain = curve_stats(dates, values, Window(0, 29), 0.0)["sharpe"]
    with_cash = curve_stats(dates, values, Window(0, 29), 0.05)["sharpe"]
    assert with_cash < plain


def test_beta_against_itself_is_one_and_doubled_returns_two() -> None:
    rng = np.random.default_rng(1)
    r = rng.normal(0.0005, 0.01, 200)
    bench = 100 * np.cumprod(1 + r)
    beta, alpha = beta_alpha(bench, bench, Window(0, 199), 0.0)
    assert beta == pytest.approx(1)
    assert alpha == pytest.approx(0, abs=1e-12)
    levered = 100 * np.cumprod(1 + 2 * r)
    beta, alpha = beta_alpha(levered, bench, Window(0, 199), 0.0)
    assert beta == pytest.approx(2)
    assert alpha == pytest.approx(0, abs=1e-9)
    # Adding a constant 0.01% a day is alpha of 252 times that.
    _, alpha = beta_alpha(100 * np.cumprod(1 + r + 0.0001), bench, Window(0, 199), 0.0)
    assert alpha == pytest.approx(0.0252)


def test_beta_skips_days_before_the_benchmark_starts() -> None:
    bench = np.array([np.nan, np.nan, 100, 101, 102, 101, 103])
    beta, _ = beta_alpha(bench * 1.0, bench, Window(0, 6), 0.0)
    assert beta == pytest.approx(1)
    assert beta_alpha(bench, np.full(7, np.nan), Window(0, 6), 0.0) == (None, None)


def test_windows_split_at_the_holdout() -> None:
    dates = weekdays(MONDAY, 10)
    split = windows(dates, dates[6])
    assert split["full"] == Window(0, 9)
    assert split["train"] == Window(0, 5)
    assert split["holdout"] == Window(5, 9)
    assert windows(dates, None)["train"] is None
    assert windows(dates, dates[0])["holdout"] is None  # nothing before it
    assert windows(dates, date(2030, 1, 1))["holdout"] is None


def test_train_and_holdout_chain_into_the_whole() -> None:
    dates = weekdays(MONDAY, 60)
    values = 100 * np.cumprod(1 + np.random.default_rng(2).normal(0, 0.01, 60))
    metrics, _ = report(dates, points(dates, values), {}, [], holdout_from=dates[40], cash_rate=0.0)
    p = metrics["periods"]
    assert (1 + p["train"]["total_return"]) * (1 + p["holdout"]["total_return"]) == pytest.approx(
        1 + p["full"]["total_return"]
    )
    assert p["holdout"]["start"] == dates[39].isoformat()


def test_benchmarks_excess_return_and_exposure() -> None:
    dates = weekdays(MONDAY, 3)
    metrics, _ = report(
        dates,
        points(dates, [100, 110, 120], exposure=0.5),
        {"SPY": [None, 200, 210], "QQQ": [50, 50, 55]},
        [],
        holdout_from=None,
        cash_rate=0.0,
    )
    full = metrics["periods"]["full"]
    assert metrics["benchmark"] == full["benchmark"] == "SPY"
    assert full["benchmarks"]["SPY"]["total_return"] == pytest.approx(0.05)
    assert full["benchmarks"]["QQQ"]["total_return"] == pytest.approx(0.1)
    assert full["excess_return"] == pytest.approx(0.2 - 0.05)
    assert full["exposure"] == 0.5


def test_turnover_is_half_the_traded_dollars_over_average_equity_per_year() -> None:
    dates = [MONDAY + timedelta(days=i) for i in range(366)]
    values = [100_000.0] * 366
    eq = points(dates, values, traded={0: 100_000.0, 365: 100_000.0})
    metrics, _ = report(dates, eq, {}, [], holdout_from=None, cash_rate=0.0)
    assert metrics["periods"]["full"]["turnover"] == pytest.approx(365.25 / 365)


def test_trades_count_in_the_period_they_close() -> None:
    dates = weekdays(MONDAY, 20)
    trades = [
        trip(dates[0], dates[5], 0.1),
        trip(dates[3], dates[12], -0.05),
        trip(dates[11], dates[15], 0.02),
        trip(dates[16], None, 0.3),  # still open
    ]
    metrics, _ = report(
        dates, points(dates, [100.0] * 20), {}, trades, holdout_from=dates[10], cash_rate=0.0
    )
    p = metrics["periods"]
    assert (p["full"]["trades"], p["full"]["trades_opened"]) == (3, 4)
    assert p["full"]["hit_rate"] == pytest.approx(2 / 3)
    assert p["full"]["average_trade"] == pytest.approx((0.1 - 0.05 + 0.02) / 3)
    assert (p["train"]["trades"], p["train"]["trades_opened"]) == (1, 2)
    assert (p["holdout"]["trades"], p["holdout"]["trades_opened"]) == (2, 2)
    assert p["holdout"]["hit_rate"] == 0.5


def test_as_held_is_reported_beside_the_strategy() -> None:
    dates = weekdays(MONDAY, 3)
    metrics, by_year = report(
        dates,
        points(dates, [100, 100, 100]),
        {},
        [],
        holdout_from=None,
        cash_rate=0.0,
        as_held=points(dates, [100, 150, 200]),
    )
    assert metrics["as_held"]["full"]["total_return"] == pytest.approx(1.0)
    assert metrics["as_held"]["train"] is None
    assert by_year == [{"year": 2025, "strategy": 0.0, "as_held": 1.0}]


def test_yearly_returns_chain_from_the_year_before() -> None:
    dates = [
        date(2023, 12, 28),
        date(2023, 12, 29),
        date(2024, 6, 3),
        date(2024, 12, 31),
        date(2025, 1, 2),
    ]
    curves = {
        "strategy": np.array([100, 110, 121, 132, 99.0]),
        "SPY": np.array([np.nan, np.nan, 50, 55, 66.0]),
    }
    rows = yearly(dates, curves)
    assert [r["year"] for r in rows] == [2023, 2024, 2025]
    assert rows[0]["strategy"] == pytest.approx(0.1)
    assert rows[0]["SPY"] is None
    assert rows[1]["strategy"] == pytest.approx(0.2)
    assert rows[1]["SPY"] == pytest.approx(0.1)  # from its first price in the year
    assert rows[2]["strategy"] == pytest.approx(-0.25)
    assert rows[2]["SPY"] == pytest.approx(0.2)


def test_too_short_to_measure() -> None:
    dates = weekdays(MONDAY, 1)
    metrics, _ = report(dates, points(dates, [100.0]), {}, [], holdout_from=None, cash_rate=0.0)
    full = metrics["periods"]["full"]
    assert full["total_return"] is None
    assert full["turnover"] is None
