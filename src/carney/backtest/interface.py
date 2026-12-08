"""The strategy interface (BT-11).

A strategy is a class with a name, a Pydantic parameter model and a ``decisions`` method. It reads
whatever it needs from the database and returns ``Decision``s: what to buy, stamped with when the
information behind it became public. The engine does the rest (BT-1): it fills a decision at the
first open after that moment, sizes positions, charges costs, and exits them.

Two kinds of decision:

- ``open``: open a position in each item and hold it ``hold_days`` trading days (event strategies:
  insider clusters, filtered events). Positions are sized by the run's ``sizing``.
- ``target``: rebalance the whole portfolio to the items' weights (copy strategies: 13F). Weights
  sum to at most 1; the rest is cash. Positions not in the target are sold.

A strategy must only use information public by each decision's ``public_date`` (and
``accepted_at``, when known). The engine enforces the fill side; the strategy is responsible for
choosing what to buy from information public at the time, and its tests must show it. Add your
own strategy by subclassing ``Strategy`` in a module listed in ``backtest.strategy_modules`` of the
configuration and decorating it with ``register``::

    from carney.backtest.interface import Decision, EventParams, Item, Strategy, register

    class Params(EventParams):
        min_value: float = 1_000_000

    @register
    class BigBuys(Strategy):
        name = "big_buys"
        title = "Large insider purchases"
        description = "Buys after any insider purchase of at least min_value."
        Params = Params

        def decisions(self, ctx, params):
            for row in ...:  # query ctx.session for the events
                yield Decision(
                    public_date=row.public_date,
                    accepted_at=row.accepted_at,
                    kind="open",
                    items=(Item(security_id=row.security_id, value=row.value),),
                )
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from carney.config import Settings

Kind = Literal["open", "target"]

#: Why an item was not traded (the bias report, BT-8).
UNRESOLVED = "unresolved"  # no security for the disclosed one (unmapped CUSIP, no ticker)
NO_PRICES = "no_prices"  # the security has no price history (PX-4)
PRICE_MISMATCH = "price_mismatch"  # its prices probably belong to another security
NO_BAR = "no_bar"  # no price near the entry date (not trading then, or a gap)
CAPACITY = "capacity"  # every position slot taken, or no cash left
ALREADY_HELD = "already_held"  # an open position in it already; its hold is extended
SKIP_REASONS = (UNRESOLVED, NO_PRICES, PRICE_MISMATCH, NO_BAR, CAPACITY, ALREADY_HELD)


@dataclass(frozen=True)
class Item:
    """One security a decision buys."""

    #: The priced security; None when the disclosed security couldn't be identified.
    security_id: int | None
    #: ``target``: the portfolio weight (0 to 1). ``open``: ignored (see ``value``).
    weight: float = 0.0
    #: Dollars disclosed (trade value, 13F position value): sizes ``open`` positions when sizing
    #: is ``value``, and weighs the bias report.
    value: float = 0.0
    #: What to show: a ticker, or the name as disclosed.
    label: str | None = None
    #: Set by the strategy (or the runner) when the item can't be traded: one of SKIP_REASONS.
    skip: str | None = None


@dataclass(frozen=True)
class Decision:
    #: When the information became public: entry is at the first open after it (BT-1).
    public_date: date
    accepted_at: datetime | None
    kind: Kind
    items: tuple[Item, ...]
    #: Where the decision came from (accession numbers, a cluster's filings), for the trade log.
    ref: str | None = None
    #: The date the disclosed holdings are as of (a 13F's period end), for "as-held" (BT-9).
    as_of: date | None = None
    #: ``target`` only: spread unpriced items' weight over the priced ones (scale to 100%).
    normalize: bool = False


class RunParams(BaseModel):
    """Parameters every run takes (BT-3, BT-4, BT-6)."""

    model_config = ConfigDict(extra="forbid")

    start: Annotated[date, Field(description="First trading day simulated")] = date(2020, 1, 1)
    end: Annotated[
        date | None, Field(description="Last trading day simulated (default: the latest prices)")
    ] = None
    holdout_from: Annotated[
        date | None,
        Field(
            description="Train/holdout split: days from this one on are out-of-sample (BT-6). "
            "Choose it before looking at results, and look at the holdout once."
        ),
    ] = None
    capital: Annotated[float, Field(gt=0, description="Initial capital, dollars")] = 100_000.0
    cost_bps: Annotated[
        float, Field(ge=0, le=500, description="Transaction cost per side, basis points")
    ] = 10.0
    slippage_bps: Annotated[
        float, Field(ge=0, le=500, description="Slippage per side, basis points")
    ] = 0.0
    cash_rate: Annotated[
        float, Field(ge=0, le=0.25, description="Annual return on uninvested cash (0.04 = 4%)")
    ] = 0.0
    on_missing_prices: Annotated[
        Literal["last_price", "zero"],
        Field(
            description="A held security whose prices stop (delisted, or no longer fetched) is "
            "sold at its last price, or written off at zero (BT-4)"
        ),
    ] = "last_price"
    benchmarks: Annotated[
        list[str],
        Field(
            description="Benchmark tickers (default: the configured benchmarks); the first "
            "is used for beta, alpha and excess returns"
        ),
    ] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dates(self) -> RunParams:
        if self.end is not None and self.end < self.start:
            raise ValueError("end is before start")
        if self.holdout_from is not None and (
            self.holdout_from <= self.start
            or (self.end is not None and self.holdout_from > self.end)
        ):
            raise ValueError("holdout_from must fall after start and no later than end")
        self.benchmarks = list(
            dict.fromkeys(b.strip().upper().replace(".", "-") for b in self.benchmarks if b.strip())
        )
        return self


class EventParams(RunParams):
    """Parameters of strategies that open positions on events and hold them (BT-3)."""

    sizing: Annotated[
        Literal["equal", "value"],
        Field(
            description="equal: each position gets one slot (equity / max_positions); value: the "
            "day's new positions share their slots in proportion to the dollars disclosed"
        ),
    ] = "equal"
    max_positions: Annotated[int, Field(ge=1, le=1000, description="Positions held at most")] = 20
    max_weight: Annotated[
        float, Field(gt=0, le=1, description="Largest share of equity one new position may take")
    ] = 0.1
    hold_days: Annotated[
        int, Field(ge=1, le=2520, description="Trading days each position is held")
    ] = 60


class Strategy(ABC):
    """A backtestable strategy (BT-11). Subclass, set the class attributes, implement
    ``decisions``, and ``register`` it."""

    name: ClassVar[str]
    title: ClassVar[str]
    description: ClassVar[str]
    Params: ClassVar[type[RunParams]] = RunParams
    #: Which disclosures it follows (for the bias report's unparsed-document counts).
    sources: ClassVar[tuple[str, ...]] = ()
    #: What ``as_held`` is called and what it means, for the report.
    as_held_label: ClassVar[str] = "As held"
    as_held_note: ClassVar[str] = (
        "“As held” enters each disclosed portfolio at its as-of date (a 13F’s quarter end) with "
        "no costs: no copier could have had it, and the gap to the strategy is the cost of "
        "waiting for the filing."
    )

    @abstractmethod
    def decisions(self, ctx: DataContext, params: RunParams) -> Iterable[Decision]:
        """Every decision from information public between ``params.start`` (or earlier, for
        holdings already known then) and ``ctx.end``, in any order."""

    def as_held(self, ctx: DataContext, params: RunParams) -> Iterable[Decision] | None:
        """Decisions entered at the holdings' as-of date instead of their public date (BT-9):
        what holding the positions all along returned, which no copier could have achieved.
        None when the idea doesn't apply."""
        return None


@dataclass
class DataContext:
    """What a strategy may read: the database session and settings, and the simulated period."""

    session: Session
    settings: Settings
    start: date
    end: date
    #: Notes for the bias report (e.g. "CUSIP mappings use today's knowledge").
    notes: list[str] = field(default_factory=list)


_REGISTRY: dict[str, type[Strategy]] = {}


def register[T: type[Strategy]](cls: T) -> T:
    """Class decorator: make a strategy available to runs, the API and the UI."""
    existing = _REGISTRY.get(cls.name)
    if existing is not None and existing is not cls:
        raise ValueError(f"strategy {cls.name!r} is already registered by {existing.__module__}")
    _REGISTRY[cls.name] = cls
    return cls


def registered() -> dict[str, type[Strategy]]:
    return dict(_REGISTRY)


def unregister(name: str) -> None:
    """For tests."""
    _REGISTRY.pop(name, None)


def item_value_total(items: Sequence[Item]) -> float:
    return sum(i.value for i in items)
