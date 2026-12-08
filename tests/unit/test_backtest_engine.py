"""The backtest engine: fills, sizing, costs, exits, rebalancing and missing prices."""

from __future__ import annotations

import pytest

from carney.backtest.engine import (
    ENTERED,
    HOLD,
    MISSING,
    OPEN,
    PENDING,
    REBALANCE,
    WRITE_OFF,
    SimParams,
    as_held_decisions,
    benchmark_curve,
    simulate,
)
from carney.backtest.interface import ALREADY_HELD, CAPACITY, NO_BAR, NO_PRICES, UNRESOLVED
from tests.backtest_support import MONDAY, book, flat, opening, target, weekdays

CAL = weekdays(MONDAY, 30)


def test_open_fills_at_the_next_open_and_exits_at_the_hold_close_with_costs() -> None:
    # Day 1 (Tuesday) opens at 100; day 3 closes at 110.
    prices = {1: [(90, 90), (100, 100), (105, 105), (108, 110), *flat(110, 26)]}
    result = simulate(
        [opening(CAL[0], 1)],  # public Monday, no acceptance time: Tuesday's open
        book(CAL, prices),
        SimParams(capital=100_000, cost_bps=10, max_positions=10, max_weight=0.1, hold_days=3),
    )
    [trip] = result.trades
    assert trip.entry_date == CAL[1]
    assert trip.exit_date == CAL[3]
    assert trip.exit_reason == HOLD
    assert trip.days == 3
    assert trip.invested == pytest.approx(10_000 * 1.001)
    assert trip.proceeds == pytest.approx(100 * 110 * 0.999)
    assert trip.ret == pytest.approx(10_989 / 10_010 - 1)
    assert result.equity[0].equity == 100_000
    assert result.equity[1].exposure == pytest.approx(10_000 / (100_000 - 10))
    assert result.equity[-1].equity == pytest.approx(100_000 - 10_010 + 10_989)
    assert result.costs == pytest.approx(10 + 11)
    assert result.outcomes[ENTERED].count == 1


def test_slippage_counts_like_a_cost() -> None:
    prices = {1: flat(100, 30)}
    result = simulate(
        [opening(CAL[0], 1)],
        book(CAL, prices),
        SimParams(cost_bps=5, slippage_bps=5, max_positions=10, hold_days=2),
    )
    assert result.trades[0].ret == pytest.approx(0.999 / 1.001 - 1)


def test_capacity_takes_the_largest_disclosures_first() -> None:
    prices = {1: flat(10, 30), 2: flat(10, 30), 3: flat(10, 30)}
    result = simulate(
        [opening(CAL[0], 1, 2, 3, values=[5, 50, 20])],
        book(CAL, prices),
        SimParams(max_positions=2, max_weight=1, hold_days=5),
    )
    assert sorted(t.security_id for t in result.trades) == [2, 3]
    assert result.outcomes[CAPACITY].count == 1
    assert result.outcomes[CAPACITY].value == 5


def test_value_sizing_shares_the_slots_by_dollars_disclosed() -> None:
    prices = {1: flat(10, 30), 2: flat(10, 30)}
    result = simulate(
        [opening(CAL[0], 1, 2, values=[300, 100])],
        book(CAL, prices),
        SimParams(cost_bps=0, sizing="value", max_positions=4, max_weight=1, hold_days=5),
    )
    invested = {t.security_id: t.invested for t in result.trades}
    # Two slots of 25,000 shared 3:1.
    assert invested == {1: pytest.approx(37_500), 2: pytest.approx(12_500)}


def test_max_weight_caps_a_position() -> None:
    result = simulate(
        [opening(CAL[0], 1)],
        book(CAL, {1: flat(10, 30)}),
        SimParams(cost_bps=0, max_positions=1, max_weight=0.25, hold_days=5),
    )
    assert result.trades[0].invested == pytest.approx(25_000)


def test_never_spends_more_than_the_cash() -> None:
    prices = {s: flat(10, 30) for s in range(1, 5)}
    decisions = [opening(CAL[0], 1, 2), opening(CAL[1], 3, 4)]
    result = simulate(
        decisions, book(CAL, prices), SimParams(cost_bps=10, max_positions=2, max_weight=1)
    )
    assert all(p.cash >= -1e-6 for p in result.equity)
    assert result.outcomes[CAPACITY].count == 2


def test_a_held_security_is_not_bought_again_its_hold_is_extended() -> None:
    result = simulate(
        [opening(CAL[0], 1), opening(CAL[2], 1)],
        book(CAL, {1: flat(10, 30)}),
        SimParams(max_positions=5, hold_days=3),
    )
    [trip] = result.trades
    assert trip.entry_date == CAL[1]
    assert trip.exit_date == CAL[5]  # three days from the second decision's fill day (CAL[3])
    assert result.outcomes[ALREADY_HELD].count == 1


def test_skipped_items_and_unpriced_securities_are_counted() -> None:
    decision = target(CAL[0], {1: 0.5, 2: 0.3, None: 0.2}, skip={None: UNRESOLVED})
    result = simulate([decision], book(CAL, {1: flat(10, 30)}), SimParams())
    assert result.outcomes[UNRESOLVED].count == 1
    assert result.outcomes[NO_PRICES].count == 1
    assert result.outcomes[ENTERED].count == 1


def test_a_missing_bar_on_entry_waits_a_few_days_then_gives_up() -> None:
    late = [None, None, (10, 10), *flat(10, 27)]  # trades from the third day
    never = [None] * 12 + flat(10, 18)  # not for 12 days
    result = simulate(
        [opening(CAL[0], 1, 2)], book(CAL, {1: late, 2: never}), SimParams(hold_days=2)
    )
    assert [t.security_id for t in result.trades] == [1]
    assert result.trades[0].entry_date == CAL[2]
    assert result.outcomes[NO_BAR].count == 1


def test_decisions_after_the_period_are_pending() -> None:
    result = simulate(
        [opening(CAL[-1], 1)],  # public on the last day: the next open is past the end
        book(CAL, {1: flat(10, 30)}),
        SimParams(),
    )
    assert result.trades == []
    assert result.outcomes[PENDING].count == 1


def test_positions_still_held_at_the_end_are_open_trades() -> None:
    prices = {1: [*flat(10, 29), (10, 12)]}
    result = simulate([opening(CAL[0], 1)], book(CAL, prices), SimParams(cost_bps=0, hold_days=100))
    [trip] = result.trades
    assert trip.exit_reason == OPEN
    assert trip.exit_date is None
    assert trip.ret == pytest.approx(0.2)


@pytest.mark.parametrize(
    ("treatment", "reason", "ret"), [("last_price", MISSING, 0.5), ("zero", WRITE_OFF, -1.0)]
)
def test_a_series_that_stops_exits_at_its_last_price_or_zero(
    treatment: str, reason: str, ret: float
) -> None:
    prices = {1: [(10, 10), (10, 10), (12, 15)]}  # delisted after the third day
    result = simulate(
        [opening(CAL[0], 1)],
        book(CAL, prices),
        SimParams(cost_bps=0, on_missing_prices=treatment, hold_days=100),
    )
    [trip] = result.trades
    assert trip.exit_reason == reason
    # Exits once GAP_DAYS (6) calendar days pass without a bar: day 2 is a Wednesday, so the
    # following Wednesday is 7 days later.
    assert trip.exit_date == CAL[7]
    assert trip.ret == pytest.approx(ret)
    assert result.exits == {reason: 1}


def test_a_dividend_during_the_hold_is_earned_through_total_return_prices() -> None:
    # Close stays 100; a 2% dividend goes ex on day 3, so earlier adjusted closes are 98.
    prices = {1: [(100, 100, 98)] * 3 + [(98, 100, 100)] * 27}
    result = simulate([opening(CAL[0], 1)], book(CAL, prices), SimParams(cost_bps=0, hold_days=5))
    assert result.trades[0].ret == pytest.approx(100 / 98 - 1)


def test_a_split_during_the_hold_changes_nothing() -> None:
    # A 2-for-1 split on day 3: traded prices halve, adjusted prices don't.
    prices = {1: [(200, 200, 100)] * 3 + [(100, 100, 100)] * 27}
    result = simulate([opening(CAL[0], 1)], book(CAL, prices), SimParams(cost_bps=0, hold_days=5))
    assert result.trades[0].ret == pytest.approx(0.0)


def test_cash_earns_the_cash_rate() -> None:
    cal = weekdays(MONDAY, 253)
    result = simulate([], book(cal, {}), SimParams(capital=100_000, cash_rate=0.05))
    # 253 days of interest after the first close: a little over a year at 5%.
    assert result.equity[-1].equity == pytest.approx(105_000 * 1.05 ** (1 / 252), rel=1e-6)


def test_rebalance_to_targets_sells_what_is_left_out() -> None:
    prices = {1: flat(10, 30), 2: flat(20, 30), 3: flat(5, 30)}
    decisions = [
        target(CAL[0], {1: 0.5, 2: 0.5}),
        target(CAL[5], {2: 0.25, 3: 0.25}),
    ]
    result = simulate(decisions, book(CAL, prices), SimParams(cost_bps=0))
    trips = {(t.security_id, t.exit_reason) for t in result.trades}
    assert trips == {(1, REBALANCE), (2, OPEN), (3, OPEN)}
    day = result.equity[6]
    assert day.exposure == pytest.approx(0.5)
    assert day.cash == pytest.approx(50_000)


def test_normalize_spreads_unpriced_weight_over_priced_holdings() -> None:
    prices = {1: flat(10, 30)}
    kept = simulate([target(CAL[0], {1: 0.4, 2: 0.4})], book(CAL, prices), SimParams(cost_bps=0))
    scaled = simulate(
        [target(CAL[0], {1: 0.4, 2: 0.4}, normalize=True)],
        book(CAL, prices),
        SimParams(cost_bps=0),
    )
    assert kept.equity[-1].exposure == pytest.approx(0.4)
    assert scaled.equity[-1].exposure == pytest.approx(1.0)


def test_weights_over_one_are_scaled_down() -> None:
    result = simulate(
        [target(CAL[0], {1: 0.8, 2: 0.8})],
        book(CAL, {1: flat(10, 30), 2: flat(10, 30)}),
        SimParams(cost_bps=0),
    )
    assert result.equity[-1].exposure == pytest.approx(1.0)


def test_rebalance_costs_never_overdraw_cash() -> None:
    result = simulate(
        [target(CAL[0], {1: 1.0})], book(CAL, {1: flat(10, 30)}), SimParams(cost_bps=50)
    )
    assert min(p.cash for p in result.equity) >= -1e-6
    assert result.trades[0].invested == pytest.approx(100_000, rel=1e-9)


def test_a_target_known_before_the_period_applies_on_its_first_day() -> None:
    earlier = target(MONDAY.replace(day=1), {1: 1.0})  # Saturday before CAL[0]
    result = simulate([earlier], book(CAL, {1: flat(10, 30)}), SimParams(cost_bps=0))
    assert result.trades[0].entry_date == CAL[0]


def test_small_drift_is_not_traded() -> None:
    decisions = [target(CAL[0], {1: 0.5}), target(CAL[3], {1: 0.5004})]
    result = simulate(decisions, book(CAL, {1: flat(10, 30)}), SimParams(cost_bps=10))
    assert result.bought == pytest.approx(50_000, rel=1e-3)


def test_as_held_moves_decisions_to_their_as_of_date() -> None:
    d = target(CAL[20], {1: 1.0}, as_of=CAL[2])
    [moved] = as_held_decisions([d, target(CAL[21], {1: 1.0})])
    assert moved.public_date == CAL[2]
    assert moved.accepted_at is None


def test_benchmark_curve_buys_at_the_first_open() -> None:
    prices = {9: [None, (100, 102), (102, 110), *flat(110, 27)]}
    curve = benchmark_curve(book(CAL, prices), 9, 1000)
    assert curve[0] is None
    assert curve[1] == pytest.approx(1020)
    assert curve[2] == pytest.approx(1100)
    assert benchmark_curve(book(CAL, prices), 8, 1000) == [None] * 30


def test_progress_reaches_one() -> None:
    seen: list[float] = []
    simulate([], book(CAL, {}), SimParams(), progress=seen.append)
    assert seen[0] == 0.0
    assert seen[-1] == 1.0
