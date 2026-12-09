"""Backtests (§3.5): strategies, runs, their reports, trades and equity curves.

Runs are queued here and executed by the worker (BT-13); every run is kept (BT-7).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select

from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.insider import _text
from carney.backtest import runner
from carney.backtest.interface import Strategy
from carney.db.models import Filing, RunEquityPoint, RunTrade, StrategyRun
from carney.jobs.app import defer_in

router = APIRouter(tags=["backtests"])


class StrategyInfo(BaseModel):
    name: str
    title: str
    description: str
    #: JSON Schema of the strategy's parameters (the form renders it).
    parameters: dict[str, Any]
    #: What its "as held" curve is called and means.
    as_held_label: str
    as_held_note: str


@router.get("/backtests/strategies", response_model=list[StrategyInfo])
def list_strategies(settings: SettingsDep) -> list[StrategyInfo]:
    """The strategies a run can use: the built-in templates (BT-2) and your own (BT-11)."""
    return [
        StrategyInfo(
            name=cls.name,
            title=cls.title,
            description=cls.description,
            parameters=cls.Params.model_json_schema(),
            as_held_label=cls.as_held_label,
            as_held_note=cls.as_held_note,
        )
        for cls in sorted(runner.strategies(settings).values(), key=lambda c: c.title)
    ]


class RunRequest(BaseModel):
    strategy: str
    #: The strategy's parameters (see its schema); defaults fill the rest.
    params: dict[str, Any] = {}


class Attempts(BaseModel):
    """Variants of this strategy tried on overlapping periods, this one included, and the runs
    behind them (BT-7). The best of many variants is likely luck."""

    variants: int
    runs: int


class CurveStats(BaseModel):
    """Return and risk of one curve over a period (see ``carney.backtest.metrics``)."""

    start: date | None
    end: date | None
    total_return: float | None
    #: Compound annual growth, per calendar year.
    cagr: float | None
    #: Standard deviation of daily returns, annualized.
    volatility: float | None
    #: Mean daily return over the cash rate, over its standard deviation, annualized.
    sharpe: float | None
    #: The deepest fall from a running peak (negative).
    max_drawdown: float | None
    #: As Sharpe, over the downside deviation.
    sortino: float | None = None
    drawdown_peak: date | None = None
    drawdown_trough: date | None = None


class BenchmarkStats(BaseModel):
    total_return: float | None
    cagr: float | None
    volatility: float | None
    sharpe: float | None
    max_drawdown: float | None


class PeriodReport(CurveStats):
    """The strategy over one period (BT-5), against the benchmarks over the same days."""

    #: The benchmark for beta, alpha and excess return.
    benchmark: str | None
    #: Daily returns regressed on the benchmark's; alpha annualized, over the cash rate.
    beta: float | None
    alpha: float | None
    benchmarks: dict[str, BenchmarkStats]
    #: Total return minus the benchmark's.
    excess_return: float | None
    #: Dollars bought and sold, halved, over the average equity, per year.
    turnover: float | None
    #: Average share of equity invested.
    exposure: float | None
    #: Positions closed in the period (by exit date), share closed at a gain (costs in), and
    #: their average return; positions opened in the period.
    trades: int
    hit_rate: float | None
    average_trade: float | None
    trades_opened: int


class Periods(BaseModel):
    full: PeriodReport
    #: With a holdout split: the training period, and the holdout, the only out-of-sample
    #: evidence (BT-6). Null without a split.
    train: PeriodReport | None
    holdout: PeriodReport | None


class HeldPeriods(BaseModel):
    full: CurveStats
    train: CurveStats | None
    holdout: CurveStats | None


class Report(BaseModel):
    benchmark: str | None
    holdout_from: date | None
    periods: Periods
    #: "As-held" (BT-9): the holdings entered at their as-of date (a 13F's period end), not
    #: achievable by a copier; null for strategies it doesn't apply to.
    as_held: HeldPeriods | None
    #: Dollars paid in costs and slippage; bought and sold; the final value.
    costs: float
    bought: float
    sold: float
    final_equity: float


class Tally(BaseModel):
    count: int
    #: Dollars disclosed (trade value, 13F position value).
    value: float


class DataSkipped(Tally):
    #: Shares of all signals, by count and by dollars.
    share: float | None
    value_share: float | None


class BiasReport(BaseModel):
    """What the run couldn't trade, and why (BT-8)."""

    #: Every decision item: a security a decision wanted to buy.
    signals: Tally
    #: By outcome: entered; skipped for data (unresolved, no_prices, price_mismatch, no_bar);
    #: skipped by the strategy's rules (capacity, already_held); pending (public too late).
    outcomes: dict[str, Tally]
    #: Skipped for data reasons, together.
    data_skipped: DataSkipped
    #: Positions closed, by reason (hold, rebalance, missing_prices, write_off).
    exits: dict[str, int]
    #: How positions whose prices stopped were closed: last_price | zero.
    on_missing_prices: str
    #: Documents that failed to fetch or parse (unresolved), per source, filed in the run's
    #: years: their disclosures are missing from the run.
    unparsed: dict[str, int]
    #: Standing notes: survivorship bias of free price data, and the strategy's own.
    notes: list[str]


class RunSummary(BaseModel):
    id: int
    strategy: str
    #: The strategy's title, or its name when it is no longer registered.
    title: str
    #: queued | running | cancelling | succeeded | failed | cancelled
    status: str
    progress: float
    stage: str | None
    start: date
    end: date | None
    holdout_from: date | None
    #: Runs with the same variant differ only in period, capital or benchmarks.
    variant: str
    attempts: Attempts
    #: The report (null until the run succeeds).
    metrics: Report | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None


class RunDetail(RunSummary):
    params: dict[str, Any]
    #: What data the run saw: the latest public date per source and the last price.
    snapshot: dict[str, Any]
    #: Each calendar year's return: ``year``, ``strategy``, ``as_held`` and each benchmark.
    yearly: list[dict[str, int | float | None]]
    #: Signals skipped and why (BT-8); null until the run succeeds.
    bias: BiasReport | None
    #: What the strategy's "as held" curve is called and means.
    as_held_label: str
    as_held_note: str


class RunQueued(BaseModel):
    id: int
    job_id: int


class BacktestPage(BaseModel):
    total: int
    items: list[RunSummary]


def _summary(
    run: StrategyRun,
    strategies: dict[str, type[Strategy]],
    attempts: dict[int, runner.Attempts],
    *,
    cls: Any = RunSummary,
) -> Any:
    tried = attempts.get(run.id, runner.Attempts(0, 0))
    # A run of a strategy no longer registered reads like the base class.
    strategy = strategies.get(run.strategy, Strategy)
    extra = (
        {
            "params": run.params,
            "snapshot": run.snapshot,
            "yearly": run.yearly,
            "bias": BiasReport.model_validate(run.bias) if run.bias.get("signals") else None,
            "as_held_label": strategy.as_held_label,
            "as_held_note": strategy.as_held_note,
        }
        if cls is RunDetail
        else {}
    )
    return cls(
        id=run.id,
        strategy=run.strategy,
        title=strategies[run.strategy].title if run.strategy in strategies else run.strategy,
        status=run.status,
        progress=run.progress,
        stage=run.stage,
        start=run.start,
        end=run.end,
        holdout_from=run.holdout_from,
        variant=run.variant,
        attempts=Attempts(variants=tried.variants, runs=tried.runs),
        metrics=Report.model_validate(run.metrics) if run.metrics.get("periods") else None,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error=run.error,
        **extra,
    )


@router.post(
    "/backtests",
    response_model=RunQueued,
    status_code=201,
    responses={404: {"description": "No such strategy"}, 422: {"description": "Bad parameters"}},
)
def queue_run(
    db: DbSession, settings: SettingsDep, request: Annotated[RunRequest, Body()]
) -> RunQueued:
    """Queue a backtest. A worker must be running to execute it."""
    try:
        run = runner.create_run(db, settings, request.strategy, request.params)
    except runner.UnknownStrategyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=exc.errors(include_url=False, include_context=False)
        ) from exc
    run.job_id = defer_in(db, runner.TASK, run_id=run.id, triggered_by="ui")
    db.commit()
    return RunQueued(id=run.id, job_id=run.job_id)


@router.get("/backtests", response_model=BacktestPage)
def list_runs(
    db: DbSession,
    settings: SettingsDep,
    strategy: str | None = None,
    status: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> BacktestPage:
    """The attempt log (BT-7): every run, newest first."""
    stmt = select(StrategyRun)
    if strategy:
        stmt = stmt.where(StrategyRun.strategy == strategy)
    if status:
        stmt = stmt.where(StrategyRun.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    runs = list(db.scalars(stmt.order_by(StrategyRun.id.desc()).offset(offset).limit(limit)))
    tried = runner.attempts(db, [r.id for r in runs]) if runs else {}
    known = runner.strategies(settings)
    return BacktestPage(total=total, items=[_summary(r, known, tried) for r in runs])


def _run(db: DbSession, run_id: int) -> StrategyRun:
    run = db.get(StrategyRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="No such backtest")
    return run


@router.get("/backtests/{run_id}", response_model=RunDetail)
def run_detail(db: DbSession, settings: SettingsDep, run_id: int) -> RunDetail:
    run = _run(db, run_id)
    known = runner.strategies(settings)
    return _summary(run, known, runner.attempts(db, [run.id]), cls=RunDetail)


@router.post("/backtests/{run_id}/cancel", status_code=204)
def cancel_run(db: DbSession, run_id: int) -> Response:
    """Cancel a queued run, or stop a running one at its next progress report."""
    if not runner.request_cancel(db, _run(db, run_id)):
        raise HTTPException(status_code=409, detail="This backtest has finished")
    db.commit()
    return Response(status_code=204)


class EquitySeries(BaseModel):
    #: strategy | as_held | a benchmark ticker
    name: str
    #: Value on each of ``dates`` (null before a benchmark's first price).
    values: list[float | None]


class EquityCurves(BaseModel):
    """Daily values of the strategy, "as-held" (BT-9: entered at the holdings' as-of date, not
    achievable by a copier) and the benchmarks, from the same capital."""

    dates: list[date]
    series: list[EquitySeries]
    #: The strategy's cash and exposure (share of equity invested) each day.
    cash: list[float | None]
    exposure: list[float | None]


@router.get("/backtests/{run_id}/equity", response_model=EquityCurves)
def run_equity(db: DbSession, run_id: int) -> EquityCurves:
    _run(db, run_id)
    rows = db.execute(
        select(
            RunEquityPoint.series,
            RunEquityPoint.date,
            RunEquityPoint.equity,
            RunEquityPoint.cash,
            RunEquityPoint.exposure,
        )
        .where(RunEquityPoint.run_id == run_id)
        .order_by(RunEquityPoint.series, RunEquityPoint.date)
    ).all()
    strategy = [r for r in rows if r.series == runner.STRATEGY]
    dates = [r.date for r in strategy]
    index = {d: i for i, d in enumerate(dates)}
    by_series: dict[str, list[float | None]] = {}
    for r in rows:
        values = by_series.setdefault(r.series, [None] * len(dates))
        i = index.get(r.date)
        if i is not None:
            values[i] = r.equity
    order = [runner.STRATEGY, runner.AS_HELD]
    names = [n for n in order if n in by_series] + sorted(n for n in by_series if n not in order)
    return EquityCurves(
        dates=dates,
        series=[EquitySeries(name=n, values=by_series[n]) for n in names],
        cash=[r.cash for r in strategy],
        exposure=[r.exposure for r in strategy],
    )


class TradeFiling(BaseModel):
    #: An EDGAR accession number, or a Congress report's DocID.
    accession: str
    url: str | None
    #: sec | house | senate
    source: str = "sec"


#: An EDGAR accession number, or a Congress report ("house:20012345").
_REF = re.compile(r"\b(?:(house|senate):([0-9A-Za-z]+)|(\d{10}-\d{2}-\d{6}))\b")


def _ref_keys(ref: str | None) -> list[tuple[str, str]]:
    """(source, accession) of each filing a decision's ``ref`` names."""
    return [
        (chamber, doc) if chamber else ("sec", accession)
        for chamber, doc, accession in _REF.findall(ref or "")
    ]


def _filing_links(db: DbSession, refs: list[str | None]) -> dict[tuple[str, str], str | None]:
    wanted = {key for ref in refs for key in _ref_keys(ref)}
    if not wanted:
        return {}
    accessions = {a for _, a in wanted}
    return {
        (source, accession): url
        for source, accession, url in db.execute(
            select(Filing.source, Filing.accession, Filing.url).where(
                Filing.accession.in_(accessions)
            )
        ).all()
        if (source, accession) in wanted
    }


class TradeRow(BaseModel):
    """A position from its first purchase until sold out, or still held at the end."""

    seq: int
    security_id: int
    ticker: str | None
    label: str | None
    #: The decisions behind it: the filings' accession numbers (or Congress reports, as
    #: "house:DocID" and the member).
    ref: str | None
    entry_date: date
    #: Null while still held at the end of the period.
    exit_date: date | None
    #: Dollars paid, costs included.
    invested: float
    #: Dollars received, costs deducted (or the value at the end, when still held).
    proceeds: float
    ret: float | None
    #: hold | rebalance | missing_prices | write_off | open
    exit_reason: str
    #: Trading days held, counting the entry day.
    days: int
    #: The filings among ``ref`` that carney has, with their EDGAR links (UI-9).
    filings: list[TradeFiling] = []


class TradePage(BaseModel):
    total: int
    items: list[TradeRow]


TradeSort = Literal["entry_date", "exit_date", "ret", "invested", "days", "ticker"]
_TRADE_SORTS = {
    "entry_date": RunTrade.entry_date,
    "exit_date": RunTrade.exit_date,
    "ret": RunTrade.ret,
    "invested": RunTrade.invested,
    "days": RunTrade.days,
    "ticker": RunTrade.ticker,
}


def _trades(run_id: int, exit_reason: str | None, q: str | None) -> Any:
    stmt = select(RunTrade).where(RunTrade.run_id == run_id)
    if exit_reason:
        stmt = stmt.where(RunTrade.exit_reason == exit_reason)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(RunTrade.ticker.ilike(like) | RunTrade.label.ilike(like))
    return stmt


@router.get("/backtests/{run_id}/trades", response_model=TradePage)
def run_trades(
    db: DbSession,
    run_id: int,
    exit_reason: str | None = None,
    q: Annotated[str | None, Query(description="Ticker or name")] = None,
    sort: TradeSort = "entry_date",
    order: Literal["asc", "desc"] = "asc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> TradePage:
    """The trade log (BT-5)."""
    _run(db, run_id)
    stmt = _trades(run_id, exit_reason, q)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    column = _TRADE_SORTS[sort]
    ordered = column.desc().nulls_last() if order == "desc" else column.asc().nulls_last()
    rows = list(db.scalars(stmt.order_by(ordered, RunTrade.seq).offset(offset).limit(limit)))
    links = _filing_links(db, [r.ref for r in rows])
    items = []
    for r in rows:
        row = TradeRow.model_validate(r, from_attributes=True)
        row.filings = [
            TradeFiling(accession=accession, url=links[(source, accession)], source=source)
            for source, accession in _ref_keys(r.ref)
            if (source, accession) in links
        ]
        items.append(row)
    return TradePage(total=total, items=items)


_TRADE_COLUMNS = [
    "ticker",
    "name",
    "entry_date",
    "exit_date",
    "days",
    "invested",
    "proceeds",
    "return",
    "exit_reason",
    "filings",
]


@router.get(
    "/backtests/{run_id}/trades.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def run_trades_csv(
    db: DbSession,
    run_id: int,
    exit_reason: str | None = None,
    q: str | None = None,
) -> StreamingResponse:
    """Every trade of the run as CSV."""
    _run(db, run_id)
    rows = list(db.scalars(_trades(run_id, exit_reason, q).order_by(RunTrade.seq)))

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_TRADE_COLUMNS)
        for t in rows:
            writer.writerow(
                [
                    _text(t.ticker),
                    _text(t.label),
                    t.entry_date.isoformat(),
                    t.exit_date.isoformat() if t.exit_date else "",
                    t.days,
                    round(t.invested, 2),
                    round(t.proceeds, 2),
                    "" if t.ret is None else round(t.ret, 6),
                    t.exit_reason,
                    _text(t.ref),
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="carney-backtest-{run_id}-trades.csv"'
        },
    )
