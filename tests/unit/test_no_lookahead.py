"""No look-ahead (NF-M3, SRS acceptance #4): a backtest can't profit from information before it
was public, nor read a price after the simulated day."""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pytest

from carney.backtest.engine import SimParams, as_held_decisions, simulate
from carney.backtest.prices import Bars, LookAheadError, PriceBook
from carney.sources.sec.edgar import EASTERN
from tests.backtest_support import MONDAY, book, flat, opening, target, weekdays

CAL = weekdays(MONDAY, 40)
# The stock doubles during day 10: it opens at 100 and closes at 200.
DOUBLES = [*flat(100, 10), (100, 200), *flat(200, 29)]
PARAMS = SimParams(cost_bps=0, max_positions=1, max_weight=1, hold_days=5)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    d = CAL[day]
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=EASTERN)


def test_accepted_before_the_open_captures_the_days_move() -> None:
    result = simulate([opening(CAL[10], 1, accepted=at(10, 8))], book(CAL, {1: DOUBLES}), PARAMS)
    assert result.trades[0].entry_date == CAL[10]
    assert result.trades[0].ret == pytest.approx(1.0)


@pytest.mark.parametrize(
    "accepted",
    [at(10, 9, 30), at(10, 15, 59), at(10, 18), None],
    ids=["at the open", "before the close", "after the close", "no acceptance time"],
)
def test_public_during_or_after_the_day_does_not(accepted: datetime | None) -> None:
    result = simulate([opening(CAL[10], 1, accepted=accepted)], book(CAL, {1: DOUBLES}), PARAMS)
    assert result.trades[0].entry_date == CAL[11]
    assert result.trades[0].ret == pytest.approx(0.0)


def test_a_13f_copy_enters_after_the_filing_date_not_the_period_end() -> None:
    # Holdings as of day 5 (the period end), filed on day 15; the stock doubled on day 10.
    decision = target(CAL[15], {1: 1.0}, as_of=CAL[5])
    copy = simulate([decision], book(CAL, {1: DOUBLES}), PARAMS)
    assert copy.trades[0].entry_date == CAL[16]
    assert copy.equity[-1].equity == pytest.approx(100_000)
    # Holding from the period end would have doubled: that's "as-held", which no copier gets.
    held = simulate(as_held_decisions([decision]), book(CAL, {1: DOUBLES}), PARAMS)
    assert held.trades[0].entry_date == CAL[6]
    assert held.equity[-1].equity == pytest.approx(200_000)


def test_every_fill_is_on_or_after_the_public_date() -> None:
    rng = np.random.default_rng(7)
    cal = weekdays(MONDAY, 120)
    prices = {
        s: [(p, p) for p in 50 * np.exp(np.cumsum(rng.normal(0, 0.02, 120)))] for s in range(10)
    }
    decisions = [
        opening(cal[int(i)], int(s), values=[float(v)])
        for i, s, v in zip(
            rng.integers(0, 110, 60), rng.integers(0, 10, 60), rng.uniform(1, 100, 60), strict=True
        )
    ]
    result = simulate(decisions, book(cal, prices), SimParams(max_positions=5, hold_days=10))
    public = {}
    for d in decisions:
        sid = d.items[0].security_id
        public[sid] = min(public.get(sid, d.public_date), d.public_date)
    assert result.trades
    for trip in result.trades:
        assert trip.entry_date > public[trip.security_id]


def test_future_prices_do_not_change_the_past() -> None:
    """Rewriting every price after day t leaves the equity curve up to t unchanged."""
    rng = np.random.default_rng(3)
    cal = weekdays(MONDAY, 80)
    base = {s: [(p, p * 1.01) for p in rng.uniform(20, 80, 80)] for s in range(6)}
    cut = 40
    changed = {
        s: rows[:cut] + [(o * 3, c * 0.2) for o, c in rows[cut:]] for s, rows in base.items()
    }
    decisions = [opening(cal[i], i % 6, values=[float(i)]) for i in range(0, 70, 3)] + [
        target(cal[i], {i % 6: 0.3, (i + 1) % 6: 0.3}) for i in (20, 50)
    ]
    a = simulate(decisions, book(cal, base), SimParams(max_positions=4, hold_days=7))
    b = simulate(decisions, book(cal, changed), SimParams(max_positions=4, hold_days=7))
    assert [p.equity for p in a.equity[:cut]] == [p.equity for p in b.equity[:cut]]
    assert [p.equity for p in a.equity[cut:]] != [p.equity for p in b.equity[cut:]]


def test_the_price_view_refuses_later_days() -> None:
    cal = weekdays(MONDAY, 5)
    view = book(cal, {1: flat(10, 5)}).view()
    view.today = 2
    assert view.close(1, 2) == 10
    assert view.open(1, 0) == 10
    for read in (view.open, view.close, view.last_close):
        with pytest.raises(LookAheadError):
            read(1, 3)


def test_the_price_view_has_nothing_before_a_securitys_first_bar() -> None:
    cal = weekdays(MONDAY, 5)
    prices = PriceBook({1: Bars.from_days([])}, cal)
    view = prices.view()
    assert view.close(1) is None
    assert view.last_close(1) is None
    assert view.open(2) is None
