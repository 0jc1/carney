"""Backtest runs: create, execute, cancel, and count attempts (BT-7, BT-13).

A run is created ``queued`` with validated parameters, then executed by a worker job (or in the
CLI's process). While it runs it reports its progress and stage, at most every
``PROGRESS_SECONDS``, and checks whether it was asked to stop. Its results are saved in one
transaction at the end; a run that fails or is cancelled keeps its row with the reason.

**Attempts (BT-7).** Runs of a strategy are the same *variant* when their parameters match, the
period, capital and benchmarks aside. The attempt count of a run is the number of variants of its
strategy tried on overlapping periods (finished or still running, not failed or cancelled). The
more variants were tried, the likelier the best of them is luck.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, get_origin

from sqlalchemy import Engine, delete, func, insert, select, text, update
from sqlalchemy.orm import Session

from carney.backtest import bias
from carney.backtest import engine as sim
from carney.backtest.interface import (
    NO_PRICES,
    PRICE_MISMATCH,
    DataContext,
    Decision,
    Item,
    RunParams,
    Strategy,
    registered,
)
from carney.backtest.metrics import report
from carney.backtest.prices import PriceBook, load_bars
from carney.config import Settings
from carney.db.models import (
    PriceBar,
    PriceSeries,
    RunEquityPoint,
    RunTrade,
    Security,
    StrategyRun,
)
from carney.ingest.runs import RunCancelled
from carney.sources.prices.adjust import GAP_DAYS
from carney.sources.sec.form13f.model import FORMS_13F
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS

logger = logging.getLogger(__name__)

QUEUED, RUNNING, CANCELLING = "queued", "running", "cancelling"
SUCCEEDED, FAILED, CANCELLED = "succeeded", "failed", "cancelled"
ACTIVE = (QUEUED, RUNNING, CANCELLING)
#: Runs counted as attempts: everything but failures and cancellations.
ATTEMPTED = (QUEUED, RUNNING, CANCELLING, SUCCEEDED)
PROGRESS_SECONDS = 2.0
STALE_AFTER = timedelta(minutes=15)
#: Parameters that don't make a run another variant.
NOT_VARIANT = frozenset({"start", "end", "holdout_from", "capital", "benchmarks"})
TASK = "carney.backtest.run"
#: Equity series names besides the benchmarks' tickers.
STRATEGY, AS_HELD = "strategy", "as_held"


class UnknownStrategyError(LookupError):
    pass


class RunError(RuntimeError):
    """A run can't go ahead (no benchmark prices, nothing to simulate)."""


def strategies(settings: Settings) -> dict[str, type[Strategy]]:
    """Every registered strategy, built-in and the user's (``backtest.strategy_modules``)."""
    from carney.backtest import strategies as builtin

    builtin.load(settings.backtest.strategy_modules)
    return registered()


def validate(
    settings: Settings, name: str, params: dict[str, Any]
) -> tuple[type[Strategy], RunParams]:
    """The strategy and its validated parameters; raises ``UnknownStrategyError`` or pydantic's
    ``ValidationError``."""
    found = strategies(settings).get(name)
    if found is None:
        raise UnknownStrategyError(f"no strategy named {name!r}")
    return found, found.Params.model_validate(params)


def text_lists(cls: type[Strategy], params: dict[str, Any]) -> dict[str, Any]:
    """List parameters given as text (the CLI's ``-p benchmarks=SPY,QQQ``) split on commas."""
    out = dict(params)
    for key, value in params.items():
        field = cls.Params.model_fields.get(key)
        if field is not None and isinstance(value, str) and get_origin(field.annotation) is list:
            out[key] = [v.strip() for v in value.split(",") if v.strip()]
    return out


def variant_of(name: str, params: RunParams) -> str:
    data = {k: v for k, v in params.model_dump(mode="json").items() if k not in NOT_VARIANT}
    blob = json.dumps({"strategy": name, "params": data}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def create_run(
    session: Session,
    settings: Settings,
    name: str,
    params: dict[str, Any],
    *,
    triggered_by: str = "ui",
) -> StrategyRun:
    """A queued run (flushed, not committed)."""
    _, validated = validate(settings, name, params)
    run = StrategyRun(
        strategy=name,
        params=validated.model_dump(mode="json"),
        variant=variant_of(name, validated),
        start=validated.start,
        end=validated.end,
        holdout_from=validated.holdout_from,
        status=QUEUED,
        triggered_by=triggered_by,
    )
    session.add(run)
    session.flush()
    return run


@dataclass(frozen=True)
class Attempts:
    #: Variants of the strategy tried on overlapping periods, this one included.
    variants: int
    #: Runs behind them.
    runs: int


_ATTEMPTS = text(
    """
    SELECT r.id, count(DISTINCT o.variant) AS variants, count(o.id) AS runs
    FROM strategy_run AS r
    JOIN strategy_run AS o
      ON o.strategy = r.strategy
     AND o.status = ANY(:attempted)
     -- A run without an end (still queued) runs to the latest prices: until today.
     AND o.start <= coalesce(r."end", greatest(r.start, current_date))
     AND r.start <= coalesce(o."end", greatest(o.start, current_date))
    WHERE r.id = ANY(:ids)
    GROUP BY r.id
    """
)


def attempts(session: Session, run_ids: list[int]) -> dict[int, Attempts]:
    rows = session.execute(_ATTEMPTS, {"ids": run_ids, "attempted": list(ATTEMPTED)}).all()
    return {row.id: Attempts(row.variants, row.runs) for row in rows}


def request_cancel(session: Session, run: StrategyRun) -> bool:
    """Cancel a queued run, or ask a running one to stop. The caller commits. False when it has
    already finished."""
    if run.status == QUEUED:
        if run.job_id is not None:
            session.execute(
                text("SELECT procrastinate_cancel_job_v1(:job_id, true, false)"),
                {"job_id": run.job_id},
            )
        run.status = CANCELLED
        run.finished_at = func.now()
        return True
    if run.status == RUNNING:
        run.status = CANCELLING
        return True
    return run.status == CANCELLING


def fail_stale(engine: Engine, stale_after: timedelta = STALE_AFTER) -> int:
    """Mark runs whose process died (no progress for ``stale_after``) as failed."""
    last_sign = func.coalesce(StrategyRun.heartbeat_at, StrategyRun.started_at)
    with engine.begin() as conn:
        count = conn.execute(
            update(StrategyRun)
            .where(
                StrategyRun.status.in_([RUNNING, CANCELLING]),
                last_sign < func.now() - stale_after,
            )
            .values(status=FAILED, error="interrupted: the process stopped", finished_at=func.now())
        ).rowcount
    if count:
        logger.warning("marked %d interrupted backtest(s) as failed", count)
    return count


class Progress:
    """Saves a run's progress and checks for cancellation; cheap to call often."""

    def __init__(
        self,
        engine: Engine,
        run_id: int,
        *,
        should_stop: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.engine = engine
        self.run_id = run_id
        self.should_stop = should_stop
        self.clock = clock
        self.stage: str | None = None
        self.fraction = 0.0
        self._last = clock()

    def __call__(self, fraction: float, stage: str | None = None, *, force: bool = False) -> None:
        self.fraction = fraction
        if stage is not None and stage != self.stage:
            self.stage = stage
            force = True
        now = self.clock()
        if not force and now - self._last < PROGRESS_SECONDS:
            return
        self._last = now
        with self.engine.begin() as conn:
            status = conn.execute(
                update(StrategyRun)
                .where(StrategyRun.id == self.run_id)
                .values(progress=round(fraction, 4), stage=self.stage, heartbeat_at=func.now())
                .returning(StrategyRun.status)
            ).scalar_one()
        if status == CANCELLING or (self.should_stop is not None and self.should_stop()):
            raise RunCancelled(f"backtest {self.run_id} was cancelled")

    def part(self, lo: float, hi: float, stage: str) -> Callable[[float], None]:
        """A callback mapping 0..1 onto lo..hi of the whole run."""
        self(lo, stage)
        return lambda f: self(lo + (hi - lo) * f)


def _finish(engine: Engine, run_id: int, status: str, error: str | None = None) -> None:
    with engine.begin() as conn:
        conn.execute(
            update(StrategyRun)
            .where(StrategyRun.id == run_id)
            .values(status=status, error=error, finished_at=func.now(), heartbeat_at=func.now())
        )


def execute(
    engine: Engine,
    settings: Settings,
    run_id: int,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> str:
    """Run a queued backtest to the end; returns its final status. Raises ``RunCancelled``
    when it was cancelled while running (after recording it)."""
    with engine.begin() as conn:
        started = conn.execute(
            update(StrategyRun)
            .where(StrategyRun.id == run_id, StrategyRun.status == QUEUED)
            .values(status=RUNNING, started_at=func.now(), heartbeat_at=func.now(), progress=0)
            .returning(StrategyRun.id)
        ).scalar_one_or_none()
    if started is None:
        logger.info("backtest %d is not queued; nothing to do", run_id)
        with Session(engine) as session:
            run = session.get(StrategyRun, run_id)
            return run.status if run else FAILED
    progress = Progress(engine, run_id, should_stop=should_stop)
    try:
        with Session(engine) as session:
            outcome = _simulate(session, settings, run_id, progress)
            progress(0.95, "saving", force=True)
            _save(session, run_id, outcome)
            session.commit()
    except RunCancelled:
        _finish(engine, run_id, CANCELLED)
        logger.info("backtest %d cancelled", run_id)
        raise
    except Exception as exc:
        _finish(engine, run_id, FAILED, f"{type(exc).__name__}: {exc}"[:4000])
        logger.exception("backtest %d failed", run_id)
        return FAILED
    with engine.begin() as conn:
        conn.execute(
            update(StrategyRun)
            .where(StrategyRun.id == run_id)
            .values(status=SUCCEEDED, progress=1, stage=None, finished_at=func.now())
        )
    logger.info("backtest %d succeeded", run_id)
    return SUCCEEDED


@dataclass
class Outcome:
    """Everything a finished run saves."""

    end: date
    calendar: list[date]
    result: sim.SimResult
    as_held: sim.SimResult | None
    #: Benchmark ticker -> value each calendar day (None before its first bar).
    benchmarks: dict[str, list[float | None]]
    tickers: dict[int, str]
    snapshot: dict[str, Any]
    params: RunParams
    notes: list[str]
    #: Unresolved parse failures of the strategy's sources (BT-8).
    unparsed: dict[str, int]


def _benchmark_ids(session: Session, tickers: list[str]) -> dict[str, int]:
    rows = session.execute(
        select(Security.ticker, Security.id)
        .join(PriceSeries, PriceSeries.security_id == Security.id)
        .where(Security.ticker.in_(tickers), PriceSeries.status == "ok")
    ).all()
    found = dict(rows)
    return {t: found[t] for t in tickers if t in found}


def _mark_unpriced(session: Session, decisions: list[Decision]) -> list[Decision]:
    """Items whose security has no usable price history are skipped, with the reason."""
    ids = {i.security_id for d in decisions for i in d.items if i.security_id is not None}
    if not ids:
        return decisions
    status = {
        sid: (st, mismatch)
        for sid, st, mismatch in session.execute(
            select(PriceSeries.security_id, PriceSeries.status, PriceSeries.mismatch).where(
                PriceSeries.security_id.in_(ids)
            )
        )
    }

    def check(item: Item) -> Item:
        if item.skip is not None or item.security_id is None:
            return item
        st, mismatch = status.get(item.security_id, (None, False))
        if st != "ok":
            return _skip(item, NO_PRICES)
        if mismatch:
            return _skip(item, PRICE_MISMATCH)
        return item

    return [
        Decision(
            public_date=d.public_date,
            accepted_at=d.accepted_at,
            kind=d.kind,
            items=tuple(check(i) for i in d.items),
            ref=d.ref,
            as_of=d.as_of,
            normalize=d.normalize,
        )
        for d in decisions
    ]


def _skip(item: Item, reason: str) -> Item:
    return Item(
        security_id=item.security_id,
        weight=item.weight,
        value=item.value,
        label=item.label,
        skip=reason,
    )


def snapshot(session: Session) -> dict[str, Any]:
    """The latest public date of each source and the latest price: what a run saw."""

    def latest(forms: frozenset[str]) -> date | None:
        dates = [
            session.scalar(
                text("SELECT max(public_date) FROM filing WHERE form_type = :f"), {"f": f}
            )
            for f in sorted(forms)
        ]
        return max((d for d in dates if d is not None), default=None)

    insider = latest(OWNERSHIP_FORMS)
    form13f = latest(FORMS_13F)
    prices = session.scalar(select(func.max(PriceSeries.last_date)))
    congress = session.scalar(
        text("SELECT max(filed_date) FROM filing WHERE source IN ('house', 'senate')")
    )
    return {
        "insider": insider.isoformat() if insider else None,
        "13f": form13f.isoformat() if form13f else None,
        "congress": congress.isoformat() if congress else None,
        "prices": prices.isoformat() if prices else None,
        "taken_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _simulate(session: Session, settings: Settings, run_id: int, progress: Progress) -> Outcome:
    run = session.get(StrategyRun, run_id)
    if run is None:
        raise RunError(f"no backtest {run_id}")
    cls, params = validate(settings, run.strategy, run.params)
    strategy = cls()
    tickers = params.benchmarks or list(settings.prices.benchmarks)
    bench_ids = _benchmark_ids(session, tickers)
    if not bench_ids:
        raise RunError(
            f"no prices for the benchmarks ({', '.join(tickers)}): run `carney ingest prices`"
        )
    first_bench = next(iter(bench_ids.values()))
    last_price = session.scalar(
        select(func.max(PriceBar.date)).where(PriceBar.security_id == first_bench)
    )
    end = min(params.end, last_price) if params.end and last_price else (params.end or last_price)
    if end is None or end < params.start:
        raise RunError("the benchmark has no prices in the period")
    # The run's row is written only by Progress and at the end: this session stays open the whole
    # run, and a lock held by it would block the progress reports.
    snap = snapshot(session)

    progress(0.02, "finding signals", force=True)
    ctx = DataContext(session=session, settings=settings, start=params.start, end=end)
    decisions = _mark_unpriced(session, list(strategy.decisions(ctx, params)))
    held = strategy.as_held(ctx, params)
    as_held = _mark_unpriced(session, sim.as_held_decisions(held)) if held is not None else None

    progress(0.3, "loading prices")
    wanted = {
        i.security_id
        for d in decisions + (as_held or [])
        for i in d.items
        if i.skip is None and i.security_id is not None
    }
    bench_bars = load_bars(session, bench_ids.values(), params.start, end)
    calendar_bars = bench_bars.get(first_bench)
    if calendar_bars is None or len(calendar_bars) == 0:
        raise RunError(f"the benchmark {tickers[0]} has no prices in the period")
    calendar = [d.astype(object) for d in calendar_bars.dates]
    # Bars from a little before the start, so a position's last price is known on day one.
    bars = load_bars(session, wanted, params.start - timedelta(days=GAP_DAYS), end)
    bars.update(bench_bars)
    book = PriceBook(bars, calendar)

    sim_params = sim.SimParams.of(params)
    result = sim.simulate(
        decisions, book, sim_params, progress=progress.part(0.4, 0.8, "simulating")
    )
    as_held_result = None
    if as_held is not None:
        free = replace(sim_params, cost_bps=0.0, slippage_bps=0.0)
        as_held_result = sim.simulate(
            as_held, book, free, progress=progress.part(0.8, 0.9, "simulating as-held")
        )
    curves = {
        ticker: sim.benchmark_curve(book, sid, params.capital) for ticker, sid in bench_ids.items()
    }
    traded = {t.security_id for t in result.trades}
    names = (
        dict(
            session.execute(
                select(Security.id, Security.ticker).where(Security.id.in_(traded))
            ).all()
        )
        if traded
        else {}
    )
    return Outcome(
        end=end,
        calendar=calendar,
        result=result,
        as_held=as_held_result,
        benchmarks=curves,
        tickers=names,
        snapshot=snap,
        params=params,
        notes=ctx.notes,
        unparsed=bias.unparsed(session, strategy.sources, params.start, end),
    )


def _save(session: Session, run_id: int, outcome: Outcome) -> None:
    session.execute(delete(RunTrade).where(RunTrade.run_id == run_id))
    session.execute(delete(RunEquityPoint).where(RunEquityPoint.run_id == run_id))
    trades = [
        {
            "run_id": run_id,
            "seq": i,
            "security_id": t.security_id,
            "ticker": outcome.tickers.get(t.security_id),
            "label": t.label,
            "ref": t.ref,
            "entry_date": t.entry_date,
            "exit_date": t.exit_date,
            "invested": t.invested,
            "proceeds": t.proceeds,
            "ret": t.ret,
            "exit_reason": t.exit_reason,
            "days": t.days,
        }
        for i, t in enumerate(outcome.result.trades, start=1)
    ]
    if trades:
        session.execute(insert(RunTrade), trades)
    points = [
        {
            "run_id": run_id,
            "series": STRATEGY,
            "date": p.date,
            "equity": p.equity,
            "cash": p.cash,
            "exposure": p.exposure,
        }
        for p in outcome.result.equity
    ]
    if outcome.as_held is not None:
        points += [
            {
                "run_id": run_id,
                "series": AS_HELD,
                "date": p.date,
                "equity": p.equity,
                "cash": p.cash,
                "exposure": p.exposure,
            }
            for p in outcome.as_held.equity
        ]
    for ticker, values in outcome.benchmarks.items():
        points += [
            {
                "run_id": run_id,
                "series": ticker,
                "date": d,
                "equity": v,
                "cash": None,
                "exposure": None,
            }
            for d, v in zip(outcome.calendar, values, strict=True)
            if v is not None
        ]
    if points:
        session.execute(insert(RunEquityPoint), points)
    r = outcome.result
    metrics, by_year = report(
        outcome.calendar,
        r.equity,
        outcome.benchmarks,
        r.trades,
        holdout_from=outcome.params.holdout_from,
        cash_rate=outcome.params.cash_rate,
        as_held=outcome.as_held.equity if outcome.as_held else None,
    )
    metrics["costs"] = r.costs
    metrics["bought"] = r.bought
    metrics["sold"] = r.sold
    metrics["final_equity"] = r.equity[-1].equity if r.equity else outcome.params.capital
    session.execute(
        update(StrategyRun)
        .where(StrategyRun.id == run_id)
        .values(
            end=outcome.end,
            snapshot=outcome.snapshot,
            metrics=metrics,
            yearly=by_year,
            bias=bias.report(
                r,
                on_missing_prices=outcome.params.on_missing_prices,
                unparsed_documents=outcome.unparsed,
                notes=outcome.notes,
            ),
        )
    )
