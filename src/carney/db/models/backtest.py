"""Backtest runs (BT-7, §5.1): every run is kept, with its parameters, the data it saw, its
results, its trades and its equity curve."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column

_EMPTY_JSON = text("'{}'::jsonb")


class StrategyRun(Base):
    """One backtest: a strategy with fixed parameters over a period (BT-7). Never deleted, so
    the attempt log can count every variant tried."""

    __tablename__ = "strategy_run"
    __table_args__ = (Index(None, "strategy", "created_at"), Index(None, "status"))

    id: Mapped[int] = bigint_pk()
    strategy: Mapped[str] = mapped_column(String(64))
    #: The validated parameters, defaults filled in.
    params: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    #: SHA-256 of the parameters without the period, capital and benchmarks: runs with the same
    #: hash are the same variant.
    variant: Mapped[str] = mapped_column(String(64))
    start: Mapped[date] = mapped_column(Date)
    #: Null until the run starts when no end was given (the latest prices then).
    end: Mapped[date | None] = mapped_column(Date)
    holdout_from: Mapped[date | None] = mapped_column(Date)
    #: queued | running | cancelling | succeeded | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    #: 0 to 1, and what the run is doing.
    progress: Mapped[float] = mapped_column(Double, server_default="0")
    stage: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    triggered_by: Mapped[str] = mapped_column(String(16), server_default="ui")
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    #: What data the run saw: the latest public date per source and the last price date.
    snapshot: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    #: The report (BT-5, BT-6): metrics per period, per benchmark.
    metrics: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    #: Year-by-year returns: [{year, strategy, <benchmark>...}].
    yearly: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    #: The bias report (BT-8).
    bias: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    created_at: Mapped[datetime] = created_at_column()
    started_at: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class RunTrade(Base):
    """A position of a run, from its first purchase until sold out (or the end)."""

    __tablename__ = "run_trade"

    run_id: Mapped[int] = mapped_column(
        ForeignKey("strategy_run.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    security_id: Mapped[int] = mapped_column(BigInteger)
    ticker: Mapped[str | None] = mapped_column(String(16))
    #: The security as the disclosure named it.
    label: Mapped[str | None] = mapped_column(Text)
    #: The decisions behind it (accession numbers).
    ref: Mapped[str | None] = mapped_column(Text)
    entry_date: Mapped[date] = mapped_column(Date)
    exit_date: Mapped[date | None] = mapped_column(Date)
    #: Dollars paid, costs included; dollars received (or held at the end), costs deducted.
    invested: Mapped[float] = mapped_column(Double)
    proceeds: Mapped[float] = mapped_column(Double)
    ret: Mapped[float | None] = mapped_column(Double)
    #: hold | rebalance | missing_prices | write_off | open
    exit_reason: Mapped[str] = mapped_column(String(16))
    days: Mapped[int] = mapped_column(Integer)


class RunEquityPoint(Base):
    """A run's value each trading day: the strategy, "as-held" (BT-9) and each benchmark."""

    __tablename__ = "run_equity_point"

    run_id: Mapped[int] = mapped_column(
        ForeignKey("strategy_run.id", ondelete="CASCADE"), primary_key=True
    )
    #: strategy | as_held | a benchmark ticker
    series: Mapped[str] = mapped_column(String(16), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    equity: Mapped[float] = mapped_column(Double)
    cash: Mapped[float | None] = mapped_column(Double)
    exposure: Mapped[float | None] = mapped_column(Double)
