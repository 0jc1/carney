"""The provider interface (PX-2): daily bars, splits and dividends for one ticker.

Providers return prices as traded (not adjusted for later splits or dividends), whatever their
source publishes, so that series from different providers line up and stored history never needs
rewriting when a split happens.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol


@dataclass(frozen=True)
class Bar:
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: int | None


@dataclass(frozen=True)
class Action:
    date: date
    #: split | dividend
    kind: str
    #: split: new shares per old share; dividend: cash per share as paid.
    value: float


@dataclass
class History:
    provider: str
    bars: list[Bar] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)


class NoPriceDataError(Exception):
    """The provider has no prices for this ticker (unknown, delisted, or none in the range)."""


class ProviderError(Exception):
    """A temporary failure: network, rate limit, provider down. Try again later."""


class QuotaExceededError(ProviderError):
    """The provider's request quota is used up; don't ask it again during this run."""


class PriceProvider(Protocol):
    name: str

    def fetch(self, ticker: str, start: date, end: date) -> History:
        """Bars and actions from ``start`` to ``end``, both inclusive, oldest first."""

    def close(self) -> None: ...


def round_price(value: float) -> float:
    """Drop float noise (Yahoo's prices are 32-bit floats): 4 decimals, 6 below $1."""
    return round(value, 4 if abs(value) >= 1 else 6)


def split_factors(dates: list[date], actions: list[Action]) -> list[float]:
    """For each date, the product of the split ratios of splits after it: multiply a split-
    adjusted price by this to get the price as traded."""
    splits = sorted((a.date, a.value) for a in actions if a.kind == "split" and a.value > 0)
    factors = []
    for d in dates:
        factor = 1.0
        for split_date, ratio in splits:
            if split_date > d:
                factor *= ratio
        factors.append(factor)
    return factors
