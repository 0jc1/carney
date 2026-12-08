"""The strategy interface (BT-11): registration, user modules, parameters and variants."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from carney.backtest import runner
from carney.backtest.interface import (
    EventParams,
    RunParams,
    Strategy,
    register,
    registered,
    unregister,
)
from carney.config import Settings
from tests.support import VALID_UA

USER_MODULE = """
from carney.backtest.interface import Decision, EventParams, Item, Strategy, register


class Params(EventParams):
    min_value: float = 1_000_000


@register
class BigBuys(Strategy):
    name = "user_big_buys"
    title = "Large insider purchases"
    description = "Buys after any insider purchase of at least min_value."
    Params = Params

    def decisions(self, ctx, params):
        return []
"""


def test_user_strategy_modules_are_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "my_strategies.py").write_text(USER_MODULE)
    monkeypatch.syspath_prepend(str(tmp_path))
    settings = Settings(
        _env_file=None,
        sec={"user_agent": VALID_UA},
        backtest={"strategy_modules": ["my_strategies"]},
    )
    try:
        found = runner.strategies(settings)
        assert found["user_big_buys"].title == "Large insider purchases"
        _, params = runner.validate(settings, "user_big_buys", {"min_value": 5})
        assert params.min_value == 5
        assert params.hold_days == 60
    finally:
        unregister("user_big_buys")
        sys.modules.pop("my_strategies", None)


def test_a_name_registers_once() -> None:
    class One(Strategy):
        name = "test_once"
        title = description = "one"

        def decisions(self, ctx, params):
            return []

    class Other(One):
        pass

    register(One)
    try:
        register(One)  # the same class again is fine
        with pytest.raises(ValueError, match="already registered"):
            register(Other)
    finally:
        unregister("test_once")
    assert "test_once" not in registered()


def test_unknown_strategy() -> None:
    with pytest.raises(runner.UnknownStrategyError):
        runner.validate(Settings(_env_file=None), "nope", {})


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2024-01-01", "end": "2023-01-01"},
        {"start": "2024-01-01", "holdout_from": "2024-01-01"},
        {"start": "2024-01-01", "end": "2024-06-01", "holdout_from": "2024-07-01"},
        {"capital": 0},
        {"cost_bps": -1},
        {"unknown": 1},
    ],
)
def test_bad_parameters(params: dict) -> None:
    with pytest.raises(ValidationError):
        RunParams.model_validate(params)


def test_benchmarks_are_normalized() -> None:
    assert RunParams(benchmarks=[" spy", "brk.b", "SPY", ""]).benchmarks == ["SPY", "BRK-B"]


def test_variants_ignore_period_capital_and_benchmarks() -> None:
    base = EventParams(hold_days=20)
    same = EventParams(
        hold_days=20,
        start="2022-01-01",
        end="2023-01-01",
        holdout_from="2022-06-01",
        capital=5,
        benchmarks=["QQQ"],
    )
    other = EventParams(hold_days=21)
    assert runner.variant_of("x", base) == runner.variant_of("x", same)
    assert runner.variant_of("x", base) != runner.variant_of("x", other)
    assert runner.variant_of("x", base) != runner.variant_of("y", base)


def test_list_parameters_from_text() -> None:
    class Listy(Strategy):
        name = "test_listy"
        title = description = "listy"
        Params = EventParams

        def decisions(self, ctx, params):
            return []

    assert runner.text_lists(Listy, {"benchmarks": "spy, qqq", "hold_days": 5}) == {
        "benchmarks": ["spy", "qqq"],
        "hold_days": 5,
    }
