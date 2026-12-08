"""The daily simulation (BT-1, BT-3, BT-4).

Each trading day, in this order:

1. **Missing prices.** A held security without a bar for more than ``GAP_DAYS`` calendar days
   (delisted, or no longer fetched) is sold at its last close, or written off at zero, as the run
   chooses (BT-4).
2. **Rebalance** (``target`` decisions) at the open: sell what the target leaves out or holds
   less of, then buy, scaled down if costs would overdraw the cash. Trades smaller than
   ``MIN_TRADE`` of equity are skipped, so drift doesn't churn.
3. **Open** (``open`` decisions) at the open: sized by ``sizing``, at most ``max_positions``
   held, each at most ``max_weight`` of equity, never more than the cash. A security already held
   isn't bought again: its hold is extended.
4. **Hold exits** at the close, ``hold_days`` trading days after entry, counting the entry day.
5. **Mark** every position at its close (its last close when it didn't trade), accrue interest
   on cash, and record equity, cash and exposure.

A decision is filled at the first open on or after ``earliest_entry(public_date, accepted_at)``:
the same day's open when EDGAR accepted the filing before 9:30 ET, else the next trading day's
(BT-1). If the security has no bar that day, the fill waits up to ``GAP_DAYS`` calendar days. A
``target`` decision made public before the period starts is applied on the first day, since its
holdings were known then. Costs and slippage are charged on the traded value, both sides.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from carney.analytics.returns import earliest_entry
from carney.backtest.interface import (
    ALREADY_HELD,
    CAPACITY,
    NO_BAR,
    NO_PRICES,
    UNRESOLVED,
    Decision,
    EventParams,
    Item,
    RunParams,
)
from carney.backtest.prices import PriceBook, calendar_index
from carney.sources.prices.adjust import GAP_DAYS

#: Rebalancing skips trades smaller than this share of equity.
MIN_TRADE = 0.001
TRADING_DAYS = 252
ENTERED = "entered"
#: Public too late for the period (after its last day, or with no trading day left).
PENDING = "pending"
#: Exit reasons.
HOLD, REBALANCE, MISSING, WRITE_OFF, OPEN = (
    "hold",
    "rebalance",
    "missing_prices",
    "write_off",
    "open",
)


@dataclass(frozen=True)
class SimParams:
    capital: float = 100_000.0
    cost_bps: float = 10.0
    slippage_bps: float = 0.0
    cash_rate: float = 0.0
    on_missing_prices: str = "last_price"
    sizing: str = "equal"
    max_positions: int = 20
    max_weight: float = 0.1
    hold_days: int = 60

    @classmethod
    def of(cls, params: RunParams) -> SimParams:
        event = params if isinstance(params, EventParams) else None
        return cls(
            capital=params.capital,
            cost_bps=params.cost_bps,
            slippage_bps=params.slippage_bps,
            cash_rate=params.cash_rate,
            on_missing_prices=params.on_missing_prices,
            **(
                {
                    "sizing": event.sizing,
                    "max_positions": event.max_positions,
                    "max_weight": event.max_weight,
                    "hold_days": event.hold_days,
                }
                if event
                else {}
            ),
        )

    @property
    def rate(self) -> float:
        """Cost plus slippage per side, as a fraction of the traded value."""
        return (self.cost_bps + self.slippage_bps) / 10_000


@dataclass
class EquityPoint:
    date: date
    equity: float
    cash: float
    exposure: float
    #: Dollars bought plus sold that day (for turnover).
    traded: float = 0.0


@dataclass
class RoundTrip:
    """A position from its first purchase until it is sold out (or the period ends)."""

    security_id: int
    label: str | None
    ref: str | None
    entry_date: date
    exit_date: date | None
    #: Cash paid, costs included (several purchases when rebalanced).
    invested: float
    #: Cash received, costs deducted; for an open position, what it is worth at the end.
    proceeds: float
    exit_reason: str
    #: Trading days held, counting the entry day.
    days: int

    @property
    def ret(self) -> float | None:
        return self.proceeds / self.invested - 1 if self.invested > 0 else None


@dataclass
class Outcome:
    count: int = 0
    #: Dollars disclosed (``Item.value``).
    value: float = 0.0

    def add(self, item: Item) -> None:
        self.count += 1
        self.value += item.value


@dataclass
class SimResult:
    equity: list[EquityPoint]
    trades: list[RoundTrip]
    #: What became of each decision item: ENTERED, PENDING or a skip reason.
    outcomes: dict[str, Outcome]
    #: Exits by reason (hold, rebalance, missing_prices, write_off).
    exits: dict[str, int]
    bought: float = 0.0
    sold: float = 0.0
    costs: float = 0.0
    decisions: int = 0


@dataclass
class _Position:
    security_id: int
    units: float
    invested: float
    entry_t: int
    hold_until: int | None
    label: str | None
    ref: str | None
    last_close: float
    last_bar: date
    proceeds: float = 0.0


@dataclass
class _Due:
    decision: Decision
    item: Item
    entry_from: date


@dataclass
class _Book:
    """The simulation's state."""

    cash: float
    positions: dict[int, _Position] = field(default_factory=dict)
    trades: list[RoundTrip] = field(default_factory=list)
    outcomes: dict[str, Outcome] = field(default_factory=lambda: defaultdict(Outcome))
    exits: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    #: Held positions a rebalance left out but that couldn't trade that day.
    liquidate: set[int] = field(default_factory=set)
    traded_today: float = 0.0
    bought: float = 0.0
    sold: float = 0.0
    costs: float = 0.0


_NO_TIME = datetime.max.replace(tzinfo=UTC)


def _sort_key(d: Decision) -> tuple[date, datetime, str]:
    return (d.public_date, d.accepted_at or _NO_TIME, d.ref or "")


def simulate(
    decisions: Iterable[Decision],
    book: PriceBook,
    params: SimParams,
    *,
    progress: Callable[[float], None] | None = None,
) -> SimResult:
    """Simulate the decisions over ``book.calendar`` (see the module docstring)."""
    cal = book.calendar
    days = len(cal)
    view = book.view()
    state = _Book(cash=params.capital)
    rate = params.rate
    daily_interest = (1 + params.cash_rate) ** (1 / TRADING_DAYS) - 1

    opens: dict[int, list[_Due]] = defaultdict(list)
    targets: dict[int, Decision] = {}
    count = 0
    for decision in sorted(decisions, key=_sort_key):
        count += 1
        entry_from = earliest_entry(decision.public_date, decision.accepted_at)
        t = calendar_index(cal, entry_from)
        live = [item for item in decision.items if item.skip is None]
        for item in decision.items:
            if item.skip is not None:
                state.outcomes[item.skip].add(item)
        if t >= days:
            for item in live:
                state.outcomes[PENDING].add(item)
            continue
        if decision.kind == "target":
            # The latest target known by each day wins; one known before the period applies on
            # its first day.
            targets[t] = decision
        elif cal and entry_from >= cal[0]:
            opens[t].extend(_Due(decision, item, entry_from) for item in live)

    def equity_at_open(t: int) -> float:
        total = state.cash
        for p in state.positions.values():
            price = view.open(p.security_id, t)
            total += p.units * (price if price is not None else p.last_close)
        return total

    def close_trip(p: _Position, t: int, reason: str) -> None:
        state.trades.append(
            RoundTrip(
                security_id=p.security_id,
                label=p.label,
                ref=p.ref,
                entry_date=cal[p.entry_t],
                exit_date=cal[t],
                invested=p.invested,
                proceeds=p.proceeds,
                exit_reason=reason,
                days=t - p.entry_t + 1,
            )
        )
        state.exits[reason] += 1
        del state.positions[p.security_id]
        state.liquidate.discard(p.security_id)

    def sell(p: _Position, units: float, price: float, t: int, reason: str) -> None:
        value = units * price
        state.cash += value * (1 - rate)
        state.costs += value * rate
        state.sold += value
        state.traded_today += value
        p.proceeds += value * (1 - rate)
        p.units -= units
        if p.units * price < 0.01:  # sold out (allowing for rounding)
            p.units = 0.0
            close_trip(p, t, reason)

    def buy(
        security_id: int,
        value: float,
        price: float,
        t: int,
        item: Item,
        ref: str | None,
        hold_until: int | None,
    ) -> None:
        state.cash -= value * (1 + rate)
        state.costs += value * rate
        state.bought += value
        state.traded_today += value
        p = state.positions.get(security_id)
        if p is None:
            state.positions[security_id] = _Position(
                security_id=security_id,
                units=value / price,
                invested=value * (1 + rate),
                entry_t=t,
                hold_until=hold_until,
                label=item.label,
                ref=ref,
                last_close=price,
                last_bar=cal[t],
            )
        else:
            p.units += value / price
            p.invested += value * (1 + rate)

    def rebalance(decision: Decision, t: int) -> None:
        weights: dict[int, float] = defaultdict(float)
        prices: dict[int, float] = {}
        for item in decision.items:
            if item.skip is not None:
                continue
            if item.security_id is None:
                state.outcomes[UNRESOLVED].add(item)
                continue
            if item.security_id not in book:
                state.outcomes[NO_PRICES].add(item)
                continue
            price = view.open(item.security_id, t)
            if price is None:
                state.outcomes[NO_BAR].add(item)
                continue
            state.outcomes[ENTERED].add(item)
            prices[item.security_id] = price
            weights[item.security_id] += max(item.weight, 0.0)
        total = sum(weights.values())
        if total > 0 and (decision.normalize or total > 1):
            weights = defaultdict(float, {s: w / total for s, w in weights.items()})
        equity = equity_at_open(t)
        tolerance = MIN_TRADE * equity
        labels = {i.security_id: i for i in decision.items if i.security_id is not None}
        # Sell first, so the purchases can use the cash.
        for p in list(state.positions.values()):
            target = weights.get(p.security_id, 0.0) * equity
            price = view.open(p.security_id, t)
            if price is None:
                if target == 0:
                    state.liquidate.add(p.security_id)
                continue
            current = p.units * price
            if target == 0:
                sell(p, p.units, price, t, REBALANCE)
            elif current - target > tolerance:
                sell(p, (current - target) / price, price, t, REBALANCE)
        wanted: dict[int, float] = {}
        for security_id, weight in weights.items():
            held = state.positions.get(security_id)
            current = held.units * prices[security_id] if held else 0.0
            need = weight * equity - current
            if need > tolerance:
                wanted[security_id] = need
        need_total = sum(wanted.values()) * (1 + rate)
        scale = min(1.0, state.cash / need_total) if need_total > 0 else 1.0
        for security_id, need in wanted.items():
            buy(
                security_id,
                need * scale,
                prices[security_id],
                t,
                labels[security_id],
                decision.ref,
                None,
            )

    def open_positions(t: int, due: Sequence[_Due]) -> list[_Due]:
        """Fill what can be filled today; return what waits for a later bar."""
        waiting: list[_Due] = []
        candidates: dict[int, list[_Due]] = defaultdict(list)
        prices: dict[int, float] = {}
        for d in due:
            item = d.item
            if item.security_id is None:
                state.outcomes[UNRESOLVED].add(item)
                continue
            if item.security_id not in book:
                state.outcomes[NO_PRICES].add(item)
                continue
            held = state.positions.get(item.security_id)
            if held is not None and held.hold_until is not None:
                held.hold_until = max(held.hold_until, t + params.hold_days - 1)
                state.outcomes[ALREADY_HELD].add(item)
                continue
            price = view.open(item.security_id, t)
            if price is None:
                if (cal[t] - d.entry_from).days <= GAP_DAYS and t + 1 < days:
                    waiting.append(d)
                else:
                    state.outcomes[NO_BAR].add(item)
                continue
            prices[item.security_id] = price
            candidates[item.security_id].append(d)
        if not candidates:
            return waiting
        ranked = sorted(
            candidates.items(), key=lambda kv: (-sum(d.item.value for d in kv[1]), kv[0])
        )
        free = max(params.max_positions - len(state.positions), 0)
        taken, left = ranked[:free], ranked[free:]
        for _, ds in left:
            for d in ds:
                state.outcomes[CAPACITY].add(d.item)
        if not taken:
            return waiting
        equity = equity_at_open(t)
        slot = equity / params.max_positions
        cap = params.max_weight * equity
        values = {sid: sum(d.item.value for d in ds) for sid, ds in taken}
        total_value = sum(values.values())
        alloc: dict[int, float] = {}
        for sid, _ in taken:
            if params.sizing == "value" and total_value > 0:
                alloc[sid] = min(slot * len(taken) * values[sid] / total_value, cap)
            else:
                alloc[sid] = min(slot, cap)
        need = sum(alloc.values()) * (1 + rate)
        scale = min(1.0, state.cash / need) if need > 0 else 0.0
        for sid, ds in taken:
            value = alloc[sid] * scale
            if value < 1.0:
                for d in ds:
                    state.outcomes[CAPACITY].add(d.item)
                continue
            for d in ds:
                state.outcomes[ENTERED].add(d.item)
            refs = sorted({d.decision.ref for d in ds if d.decision.ref})
            buy(
                sid,
                value,
                prices[sid],
                t,
                ds[0].item,
                "; ".join(refs) or None,
                t + params.hold_days - 1,
            )
        return waiting

    equity_curve: list[EquityPoint] = []
    carried: list[_Due] = []
    step = max(days // 50, 1)
    for t in range(days):
        view.today = t
        today = cal[t]
        # 1. Positions whose prices stopped.
        for p in list(state.positions.values()):
            if view.close(p.security_id) is None and (today - p.last_bar).days > GAP_DAYS:
                if params.on_missing_prices == "zero":
                    p.units = 0.0
                    close_trip(p, t, WRITE_OFF)
                else:
                    sell(p, p.units, p.last_close, t, MISSING)
        # 2. Rebalance; and sell what an earlier rebalance couldn't.
        if t in targets:
            rebalance(targets[t], t)
        for sid in list(state.liquidate):
            p = state.positions.get(sid)
            price = view.open(sid) if p else None
            if p is None:
                state.liquidate.discard(sid)
            elif price is not None:
                sell(p, p.units, price, t, REBALANCE)
        # 3. New positions.
        due = carried + opens.pop(t, [])
        carried = open_positions(t, due) if due else []
        # 4. Hold exits at the close.
        for p in list(state.positions.values()):
            if p.hold_until is not None and t >= p.hold_until:
                price = view.close(p.security_id)
                if price is not None:
                    sell(p, p.units, price, t, HOLD)
        # 5. Mark to market.
        state.cash *= 1 + daily_interest
        invested = 0.0
        for p in state.positions.values():
            price = view.close(p.security_id)
            if price is not None:
                p.last_close = price
                p.last_bar = today
            invested += p.units * p.last_close
        equity = state.cash + invested
        equity_curve.append(
            EquityPoint(
                today,
                equity,
                state.cash,
                invested / equity if equity > 0 else 0.0,
                state.traded_today,
            )
        )
        state.traded_today = 0.0
        if progress is not None and t % step == 0:
            progress(t / days)

    for d in carried:
        state.outcomes[PENDING].add(d.item)
    for p in list(state.positions.values()):
        state.trades.append(
            RoundTrip(
                security_id=p.security_id,
                label=p.label,
                ref=p.ref,
                entry_date=cal[p.entry_t],
                exit_date=None,
                invested=p.invested,
                proceeds=p.proceeds + p.units * p.last_close,
                exit_reason=OPEN,
                days=days - p.entry_t,
            )
        )
    if progress is not None:
        progress(1.0)
    return SimResult(
        equity=equity_curve,
        trades=sorted(state.trades, key=lambda r: (r.entry_date, r.security_id)),
        outcomes=dict(state.outcomes),
        exits=dict(state.exits),
        bought=state.bought,
        sold=state.sold,
        costs=state.costs,
        decisions=count,
    )


def as_held_decisions(decisions: Iterable[Decision]) -> list[Decision]:
    """The decisions moved to their holdings' as-of date (BT-9): entered at the first open after
    it, as if the holdings had been known at once."""
    return [
        Decision(
            public_date=d.as_of,
            accepted_at=None,
            kind=d.kind,
            items=d.items,
            ref=d.ref,
            as_of=d.as_of,
            normalize=d.normalize,
        )
        for d in decisions
        if d.as_of is not None
    ]


def benchmark_curve(book: PriceBook, security_id: int, capital: float) -> list[float | None]:
    """Buying the benchmark at the first open (or first close) and holding it, marked at each
    close; None before its first bar."""
    if security_id not in book:
        return [None] * len(book.calendar)
    view = book.view()
    out: list[float | None] = []
    start: float | None = None
    for t in range(len(book.calendar)):
        view.today = t
        if start is None:
            start = view.open(security_id) or view.close(security_id)
        last = view.last_close(security_id)
        out.append(None if start is None or last is None else capital * last[0] / start)
    return out
