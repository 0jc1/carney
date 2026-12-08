"""Returns after any filtered set of insider events (AN-5).

An event is one filing's transactions of one trade type in one company that match a feed filter
(``carney.queries.feed``): they became public together, so they share an entry, the first open
after the filing was public (BT-1: the same day's open when accepted before 9:30). Each company
is priced by its main security with prices, as on the company page.

Returns are computed the way ``carney.analytics.returns.forward_returns`` computes them, on the
backtest's bulk price arrays, so tens of thousands of events take seconds.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import func
from sqlalchemy.orm import Session

from carney.analytics.returns import HORIZONS, Stats, earliest_entry, summarize
from carney.backtest.prices import Bars, load_bars
from carney.db.models import Filing, InsiderTxn
from carney.queries.feed import FeedFilter, filtered
from carney.queries.prices import default_securities, security_by_ticker
from carney.sources.prices.adjust import GAP_DAYS

#: Most events one request measures (the latest are kept).
MAX_EVENTS = 50_000

#: Event outcomes: measured, or why not.
OK = "ok"
PENDING = "pending"  # no trading day since the entry date yet
NO_PRICES = "no_prices"  # no price history, or none near the entry date
UNRESOLVED = "unresolved"  # the company has no security
MISMATCH = "mismatch"  # its prices probably belong to another security
OUTCOMES = (OK, PENDING, NO_PRICES, UNRESOLVED, MISMATCH)
#: Horizon outcomes besides OK, PENDING and NO_PRICES: the price series stops first.
ENDED = "ended"


@dataclass(frozen=True)
class Event:
    filing_id: int
    accession: str
    url: str | None
    issuer_id: int
    public_date: date
    accepted_at: datetime | None
    trade_type: str | None
    #: Matching transactions in the filing.
    trades: int
    #: Their dollar value (of those with one).
    value: float

    @property
    def entry_from(self) -> date:
        return earliest_entry(self.public_date, self.accepted_at)


def find_events(
    session: Session, flt: FeedFilter, *, limit: int | None = MAX_EVENTS
) -> tuple[list[Event], bool]:
    """The events matching ``flt``, latest first, and whether there were more than ``limit``."""
    stmt = (
        filtered(flt)
        .with_only_columns(
            InsiderTxn.filing_id,
            Filing.accession,
            Filing.url,
            InsiderTxn.issuer_id,
            Filing.public_date,
            Filing.accepted_at,
            InsiderTxn.trade_type,
            func.count(),
            func.coalesce(func.sum(InsiderTxn.value), 0),
            maintain_column_froms=True,
        )
        .group_by(
            InsiderTxn.filing_id,
            Filing.accession,
            Filing.url,
            InsiderTxn.issuer_id,
            Filing.public_date,
            Filing.accepted_at,
            InsiderTxn.trade_type,
        )
        .order_by(Filing.public_date.desc(), InsiderTxn.filing_id.desc(), InsiderTxn.trade_type)
    )
    if limit is not None:
        stmt = stmt.limit(limit + 1)
    events = [
        Event(
            filing_id=r[0],
            accession=r[1],
            url=r[2],
            issuer_id=r[3],
            public_date=r[4],
            accepted_at=r[5],
            trade_type=r[6],
            trades=r[7],
            value=float(r[8]),
        )
        for r in session.execute(stmt)
    ]
    capped = limit is not None and len(events) > limit
    return (events[:limit] if capped else events), capped


@dataclass(frozen=True)
class Horizon:
    days: int
    #: ok | pending | ended | no_prices
    status: str
    ret: float | None = None
    excess: float | None = None


@dataclass(frozen=True)
class Measured:
    event: Event
    #: ok | pending | no_prices | unresolved | mismatch
    status: str
    ticker: str | None = None
    entry_date: date | None = None
    horizons: tuple[Horizon, ...] = ()


@dataclass
class Summary:
    trade_type: str | None
    days: int
    ret: Stats
    excess: Stats
    #: Events not yet that many trading days old, and those whose prices stop first.
    pending: int = 0
    ended: int = 0


@dataclass
class Report:
    #: The benchmark's ticker, or None when carney has no prices for it.
    benchmark: str | None
    horizons: list[int]
    events: list[Measured]
    capped: bool
    outcomes: dict[str, int] = field(default_factory=dict)
    summary: list[Summary] = field(default_factory=list)


def _days(values: np.ndarray) -> np.ndarray:
    return values.astype("datetime64[D]")


def forward(
    bars: Bars,
    entries: Sequence[date],
    *,
    benchmark: Bars | None,
    market_last: date | None,
    horizons: Sequence[int],
) -> list[tuple[str, date | None, tuple[Horizon, ...]]]:
    """``forward_returns`` for many entries into one security: (status, entry date, horizons)."""
    n = len(bars)
    last = bars.dates[-1].astype(object) if n else None
    current = last is not None and (market_last is None or (market_last - last).days <= GAP_DAYS)
    starts = np.searchsorted(bars.dates, np.array(entries, dtype="datetime64[D]"), side="left")
    out: list[tuple[str, date | None, tuple[Horizon, ...]]] = []
    for entry_from, i in zip(entries, starts.tolist(), strict=True):
        if i >= n:
            status = PENDING if current else NO_PRICES
            out.append((status, None, tuple(Horizon(h, status) for h in horizons)))
            continue
        entry_day: date = bars.dates[i].astype(object)
        entry = float(bars.adj_open[i])
        if (entry_day - entry_from).days > GAP_DAYS or not entry > 0:
            out.append((NO_PRICES, None, tuple(Horizon(h, NO_PRICES) for h in horizons)))
            continue
        bench_open: float | None = None
        if benchmark is not None and len(benchmark):
            k = int(np.searchsorted(benchmark.dates, bars.dates[i], side="left"))
            if k < len(benchmark) and benchmark.dates[k] == bars.dates[i]:
                value = float(benchmark.adj_open[k])
                bench_open = value if value > 0 else None
        results = []
        for h in horizons:
            j = i + h - 1
            if j >= n:
                results.append(Horizon(h, PENDING if current else ENDED))
                continue
            ret = float(bars.adj_close[j]) / entry - 1
            excess = None
            if benchmark is not None and bench_open is not None:
                k = int(np.searchsorted(benchmark.dates, bars.dates[j], side="right")) - 1
                if k >= 0 and benchmark.dates[k] >= bars.dates[i]:
                    excess = ret - (float(benchmark.adj_close[k]) / bench_open - 1)
            results.append(Horizon(h, OK, ret=ret, excess=excess))
        out.append((OK, entry_day, tuple(results)))
    return out


def measure(
    session: Session,
    events: list[Event],
    *,
    benchmark: str | None,
    horizons: Sequence[int] = HORIZONS,
    capped: bool = False,
) -> Report:
    """Forward returns after each event, raw and against ``benchmark``, and their summary by
    trade type and horizon (events whose prices don't match their filings are left out)."""
    horizons = sorted(set(horizons))
    securities = default_securities(session, {e.issuer_id for e in events})
    status: dict[int, str] = {}
    by_security: dict[int, list[int]] = defaultdict(list)
    for k, e in enumerate(events):
        found = securities.get(e.issuer_id)
        if found is None:
            status[k] = UNRESOLVED
        elif found.series is None or found.series.status != "ok":
            status[k] = NO_PRICES
        elif found.series.mismatch:
            status[k] = MISMATCH
        else:
            by_security[found.security.id].append(k)

    bench = security_by_ticker(session, benchmark) if benchmark else None
    if bench is not None and (bench.series is None or bench.series.status != "ok"):
        bench = None
    measured: dict[int, Measured] = {}
    if by_security:
        since = min(events[k].entry_from for ks in by_security.values() for k in ks)
        # Enough calendar days for the longest horizon after the latest entry.
        latest = max(events[k].entry_from for ks in by_security.values() for k in ks)
        until = latest + timedelta(days=int(max(horizons) * 1.6) + 2 * GAP_DAYS + 10)
        ids = set(by_security) | ({bench.security.id} if bench else set())
        bars = load_bars(session, ids, since, until)
        bench_bars = bars.get(bench.security.id) if bench else None
        market_last = (
            bench_bars.dates[-1].astype(object)
            if bench_bars is not None and len(bench_bars)
            else None
        )
        tickers = {
            sid: securities[events[ks[0]].issuer_id].security.ticker
            for sid, ks in by_security.items()
        }
        for sid, ks in by_security.items():
            own = bars.get(sid)
            if own is None or len(own) == 0:
                for k in ks:
                    status[k] = NO_PRICES
                continue
            results = forward(
                own,
                [events[k].entry_from for k in ks],
                benchmark=bench_bars,
                market_last=market_last,
                horizons=horizons,
            )
            for k, (st, entry_date, hs) in zip(ks, results, strict=True):
                status[k] = st
                measured[k] = Measured(events[k], st, tickers[sid], entry_date, hs)

    out = [
        measured.get(k)
        or Measured(e, status[k], horizons=tuple(Horizon(h, status[k]) for h in horizons))
        for k, e in enumerate(events)
    ]
    counts = dict.fromkeys(OUTCOMES, 0)
    for m in out:
        counts[m.status] += 1
    return Report(
        benchmark=bench.security.ticker if bench else None,
        horizons=horizons,
        events=out,
        capped=capped,
        outcomes=counts,
        summary=_summary(out, horizons),
    )


def _summary(measured: list[Measured], horizons: Sequence[int]) -> list[Summary]:
    rets: dict[tuple[Any, int], list[float]] = defaultdict(list)
    excesses: dict[tuple[Any, int], list[float]] = defaultdict(list)
    pending: dict[tuple[Any, int], int] = defaultdict(int)
    ended: dict[tuple[Any, int], int] = defaultdict(int)
    types: dict[str | None, None] = {}
    for m in measured:
        if m.status not in (OK, PENDING):
            continue
        types.setdefault(m.event.trade_type)
        for h in m.horizons:
            key = (m.event.trade_type, h.days)
            if h.status == OK and h.ret is not None:
                rets[key].append(h.ret)
                if h.excess is not None:
                    excesses[key].append(h.excess)
            elif h.status == PENDING:
                pending[key] += 1
            elif h.status == ENDED:
                ended[key] += 1
    return [
        Summary(
            trade_type=t,
            days=h,
            ret=summarize(rets[(t, h)]),
            excess=summarize(excesses[(t, h)]),
            pending=pending[(t, h)],
            ended=ended[(t, h)],
        )
        for t in sorted(types, key=lambda t: t or "")
        for h in horizons
    ]
