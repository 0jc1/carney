"""Event returns on bulk price arrays (AN-5) agree with ``forward_returns``."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from carney.analytics.events import forward
from carney.analytics.returns import Day, Series, forward_returns
from carney.backtest.prices import Bars
from tests.backtest_support import weekdays

HORIZONS = (1, 5, 20, 60)
START = date(2025, 3, 3)


def make(days: list[date], step: float = 1.0, *, gap: tuple[int, int] | None = None) -> list[Day]:
    out = []
    for i, d in enumerate(days):
        if gap and gap[0] <= i < gap[1]:
            continue
        price = 50 + step * i + (i % 7) * 0.3
        out.append(Day(d, price - 0.2, price, price * 1.01))
    return out


CASES = {
    "plain": (make(weekdays(START, 120)), make(weekdays(START, 120), 0.5)),
    # A stock that stops early (ended), and a benchmark with a hole in it.
    "stops": (make(weekdays(START, 40)), make(weekdays(START, 120), 0.2, gap=(10, 14))),
    # A stock with a long gap: entries in it have no price.
    "gap": (make(weekdays(START, 120), gap=(30, 45)), make(weekdays(START, 120))),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_forward_matches_forward_returns(case: str) -> None:
    own, bench = CASES[case]
    entries = [START + timedelta(days=k) for k in range(-10, 190, 3)]
    market_last = bench[-1].date
    found = forward(
        Bars.from_days(own),
        entries,
        benchmark=Bars.from_days(bench),
        market_last=market_last,
        horizons=HORIZONS,
    )
    for entry_from, (status, entry_date, horizons) in zip(entries, found, strict=True):
        expected = forward_returns(
            Series(own),
            entry_from,
            benchmark=Series(bench),
            market_last=market_last,
            horizons=HORIZONS,
        )
        assert (status, entry_date) == (expected.status, expected.entry_date), entry_from
        for got, want in zip(horizons, expected.horizons, strict=True):
            assert (got.days, got.status) == (want.days, want.status), entry_from
            assert got.ret == pytest.approx(want.ret), entry_from
            assert got.excess == pytest.approx(want.excess), entry_from


def test_without_a_benchmark_there_is_no_excess() -> None:
    own = make(weekdays(START, 30))
    [(status, _, horizons)] = forward(
        Bars.from_days(own), [START], benchmark=None, market_last=None, horizons=(5,)
    )
    assert status == "ok"
    assert horizons[0].ret == pytest.approx(own[4].adj_close / own[0].adj_open - 1)
    assert horizons[0].excess is None
