"""The bias report (BT-8): skipped signals by reason, count and value, and standing notes."""

from __future__ import annotations

import pytest

from carney.backtest import bias
from carney.backtest.engine import SimParams, simulate
from carney.backtest.interface import PRICE_MISMATCH, UNRESOLVED
from tests.backtest_support import MONDAY, book, flat, opening, target, weekdays

CAL = weekdays(MONDAY, 30)


def test_every_signal_is_accounted_for() -> None:
    prices = {1: flat(10, 30), 2: flat(10, 30), 3: flat(10, 30), 5: [None] * 12 + flat(10, 18)}
    decisions = [
        opening(CAL[0], 1, 2, 3, 4, 5, values=[100, 50, 25, 10, 5]),  # 4 has no prices
        opening(CAL[1], 1, values=[7]),  # already held
        opening(CAL[-1], 2, values=[1]),  # too late: pending
        target(CAL[2], {None: 0.5, 6: 0.5}, skip={None: UNRESOLVED, 6: PRICE_MISMATCH}),
    ]
    result = simulate(decisions, book(CAL, prices), SimParams(max_positions=2, hold_days=10))
    report = bias.report(
        result, on_missing_prices="zero", unparsed_documents={"sec-insider": 3}, notes=["x", "x"]
    )
    outcomes = report["outcomes"]
    assert list(outcomes) == [
        "entered",
        "unresolved",
        "no_prices",
        "price_mismatch",
        "no_bar",
        "capacity",
        "already_held",
        "pending",
    ]
    assert outcomes["entered"] == {"count": 2, "value": 150}
    assert outcomes["capacity"] == {"count": 1, "value": 25}
    assert outcomes["no_prices"] == {"count": 1, "value": 10}
    assert outcomes["no_bar"] == {"count": 1, "value": 5}
    assert outcomes["already_held"]["count"] == 1
    assert outcomes["pending"]["count"] == 1
    assert report["signals"] == {
        "count": 9,
        "value": pytest.approx(150 + 25 + 10 + 5 + 7 + 1 + 1000),
    }
    skipped = report["data_skipped"]
    assert skipped["count"] == 4  # unresolved, no prices, mismatch, no bar
    assert skipped["share"] == pytest.approx(4 / 9)
    assert skipped["value_share"] == pytest.approx(
        (500 + 10 + 500 + 5) / report["signals"]["value"]
    )
    assert report["on_missing_prices"] == "zero"
    assert report["unparsed"] == {"sec-insider": 3}
    assert report["notes"][0] == bias.SURVIVORSHIP
    assert report["notes"][2:] == ["x"]


def test_no_signals() -> None:
    report = bias.report(
        simulate([], book(CAL, {}), SimParams()),
        on_missing_prices="last_price",
        unparsed_documents={},
    )
    assert report["signals"] == {"count": 0, "value": 0}
    assert report["data_skipped"]["share"] is None
    assert report["outcomes"] == {}
