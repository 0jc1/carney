"""Command-line interface (AD-2)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import ModuleType
from typing import Annotated

import typer
from pydantic import ValidationError

from carney import __version__
from carney.config import ConfigError, Settings, config_path, get_settings
from carney.logs import setup_logging

app = typer.Typer(no_args_is_help=True, help="carney: US trading disclosures, self-hosted.")
db_app = typer.Typer(no_args_is_help=True, help="Database schema commands.")
auth_app = typer.Typer(no_args_is_help=True, help="Sign-in settings.")
config_app = typer.Typer(no_args_is_help=True, help="Configuration commands.")
ingest_app = typer.Typer(
    no_args_is_help=True,
    help="Load disclosures. Commands run here and now, or with --queue on the worker.",
)
app.add_typer(db_app, name="db")
app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")
app.add_typer(ingest_app, name="ingest")
rebuild_app = typer.Typer(no_args_is_help=True, help="Rebuild derived tables.")
app.add_typer(rebuild_app, name="rebuild")
backtest_app = typer.Typer(
    no_args_is_help=True,
    help="Backtests. Every run is kept (the attempt log); not investment advice.",
)
app.add_typer(backtest_app, name="backtest")

QueueOption = Annotated[
    bool, typer.Option("--queue", help="Hand the job to the worker instead of running it here")
]


def _settings() -> Settings:
    settings = get_settings()
    setup_logging(settings.general.log_level)
    return settings


def _migrate(settings: Settings) -> None:
    from carney.db import migrate

    migrate.upgrade(settings.database.url)


@app.command()
def version() -> None:
    """Print the carney version."""
    typer.echo(__version__)


@config_app.command("check")
def config_check() -> None:
    """Validate the configuration and print a summary (secrets are never printed)."""
    settings = _settings()
    path = config_path()
    typer.echo(f"config file:     {path or '(none; defaults and environment only)'}")
    typer.echo(f"data dir:        {settings.general.data_dir}")
    typer.echo(f"start date:      {settings.general.start_date}")
    typer.echo(f"SEC rate limit:  {settings.sec.rate_limit} req/s")
    typer.echo(f"price providers: {', '.join(settings.prices.providers)}")
    typer.echo(f"benchmarks:      {', '.join(settings.prices.benchmarks)}")
    typer.echo(f"UI exposed:      {settings.server.is_exposed}")
    problem = settings.sec.user_agent_problem()
    if problem:
        typer.secho(f"SEC User-Agent:  NOT USABLE: {problem}", fg=typer.colors.RED)
        raise typer.Exit(1)
    typer.echo("SEC User-Agent:  ok")


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create the database schema or apply pending migrations."""
    settings = _settings()
    _migrate(settings)
    typer.echo("database is up to date")


@db_app.command("revision")
def db_revision(
    message: Annotated[str, typer.Option("--message", "-m", help="Short description")],
    empty: Annotated[bool, typer.Option(help="Skip autogenerate")] = False,
) -> None:
    """Create a new migration from model changes (development)."""
    from carney.db import migrate

    settings = _settings()
    rev = migrate.create_revision(settings.database.url, message, autogenerate=not empty)
    typer.echo(f"created revision {rev}")


@db_app.command("status")
def db_status() -> None:
    """Show applied and expected migration heads."""
    from carney.db import migrate

    settings = _settings()
    current = migrate.current_heads(settings.database.url)
    expected = migrate.expected_heads(settings.database.url)
    typer.echo(f"applied:  {', '.join(sorted(current)) or '(none)'}")
    typer.echo(f"expected: {', '.join(sorted(expected))}")
    if current != expected:
        typer.secho("migrations pending: run `carney db upgrade`", fg=typer.colors.YELLOW)
        raise typer.Exit(1)


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Listen address (default: server.host)")] = None,
    port: Annotated[int | None, typer.Option(help="Port (default: server.port)")] = None,
    migrate: Annotated[bool, typer.Option(help="Apply pending migrations first")] = True,
    reload: Annotated[bool, typer.Option(help="Reload on code changes (development)")] = False,
) -> None:
    """Run the web UI and JSON API."""
    import uvicorn

    settings = _settings()
    if migrate:
        _migrate(settings)
    uvicorn.run(
        "carney.api.app:create_app",
        factory=True,
        host=host or settings.server.host,
        port=port or settings.server.port,
        reload=reload,
        log_level=settings.general.log_level.lower(),
    )


@app.command()
def worker(
    concurrency: Annotated[int, typer.Option(help="Jobs run in parallel")] = 4,
    queue: Annotated[
        list[str] | None, typer.Option(help="Queue to listen to (repeatable; default: all)")
    ] = None,
    migrate: Annotated[bool, typer.Option(help="Apply pending migrations first")] = True,
) -> None:
    """Run the background worker: scheduled ingestion, backtests and other jobs."""
    from carney.backtest.runner import fail_stale
    from carney.db.engine import get_engine
    from carney.ingest.runs import fail_stale_runs
    from carney.jobs.app import configure
    from carney.jobs.sec import on_worker_start

    settings = _settings()
    settings.sec.require_user_agent()  # ING-4: refuse to start without a contact email
    if migrate:
        _migrate(settings)
    job_app = configure(settings)
    fail_stale_runs(get_engine())
    fail_stale(get_engine())
    on_worker_start(get_engine())
    job_app.run_worker(queues=queue or None, concurrency=concurrency, name="carney-worker")


class Source(StrEnum):
    insider = "insider"
    form13f = "13f"
    schedule13 = "13dg"
    form144 = "144"
    house = "house"
    senate = "senate"
    all = "all"


SourceOption = Annotated[
    Source,
    typer.Option(
        help="insider (Forms 3, 4, 5), 13f (Form 13F), 13dg (Schedules 13D and 13G), 144 "
        "(Form 144), house (House PTRs), senate (Senate PTRs), or all (those enabled)"
    ),
]


@dataclass(frozen=True)
class _Pipeline:
    #: The pipeline module (``backfill``, ``hourly``, ... and ``SOURCE``).
    module: ModuleType
    #: Task names are this prefix plus the pipeline kind, e.g. ``carney.sec.form13f_backfill``.
    task_prefix: str
    label: str
    #: A Congress source: no SEC access, and one daily pass instead of hourly and nightly ones.
    congress: bool = False
    #: Its history is hours of per-filing fetching: a backfill of "all" leaves it out.
    long_backfill: bool = False

    def task(self, kind: str) -> str:
        if self.congress and kind in ("hourly", "nightly"):
            kind = "daily"
        return self.task_prefix + kind


def _pipelines(source: Source) -> list[_Pipeline]:
    from carney.sources.congress.house import ingest as house
    from carney.sources.congress.senate import ingest as senate
    from carney.sources.sec.form13f import ingest as form13f
    from carney.sources.sec.form144 import ingest as form144
    from carney.sources.sec.ownership import ingest as insider
    from carney.sources.sec.schedule13 import ingest as schedule13

    settings = _settings()
    chosen = []
    if source in (Source.insider, Source.all):
        chosen.append(_Pipeline(insider, "carney.sec.insider_", "Forms 3, 4, 5"))
    if source == Source.form13f or (source == Source.all and settings.form13f.enabled):
        chosen.append(_Pipeline(form13f, "carney.sec.form13f_", "Form 13F"))
    if source == Source.schedule13 or (source == Source.all and settings.schedule13.enabled):
        chosen.append(
            _Pipeline(schedule13, "carney.sec.schedule13_", "Schedules 13D/G", long_backfill=True)
        )
    if source == Source.form144 or (source == Source.all and settings.form144.enabled):
        chosen.append(_Pipeline(form144, "carney.sec.form144_", "Form 144", long_backfill=True))
    if source == Source.house or (
        source == Source.all and settings.congress.enabled and settings.congress.house
    ):
        chosen.append(_Pipeline(house, "carney.congress.house_", "House PTRs", congress=True))
    if source == Source.senate or (
        source == Source.all and settings.congress.enabled and settings.congress.senate
    ):
        chosen.append(_Pipeline(senate, "carney.congress.senate_", "Senate PTRs", congress=True))
    return chosen


def _ingest(
    pipeline: _Pipeline, kind: str, params: dict, body: Callable[..., None], *, header: bool
) -> None:
    """Run an SEC pipeline in this process, recorded as an ingest run of its source."""
    from carney.db.engine import get_engine
    from carney.ingest.runs import RunCancelled, start_run
    from carney.sources.congress.context import open_congress
    from carney.sources.sec.context import open_sec

    settings = _settings()
    if not pipeline.congress:
        settings.sec.require_user_agent()
    engine = get_engine()
    if header:
        typer.secho(f"{pipeline.label}:", bold=True)
    opener = open_congress if pipeline.congress else open_sec
    try:
        with (
            opener(settings, engine) as ctx,
            start_run(
                engine, source=pipeline.module.SOURCE, kind=kind, triggered_by="cli", params=params
            ) as run,
        ):
            body(ctx, run)
    except (KeyboardInterrupt, RunCancelled):
        typer.secho("stopped; run the command again to resume", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(130) from None
    typer.echo(json.dumps(run.stats, indent=2, sort_keys=True, default=str))


def _run_each(
    source: Source,
    *,
    kind: str,
    task: str,
    params: dict,
    body: Callable[[ModuleType], Callable[..., None]],
    queue: bool,
    task_kwargs: dict | None = None,
) -> None:
    """Run (or queue) one pipeline kind for each chosen source, in order."""
    pipelines = _pipelines(source)
    if kind == "backfill" and source == Source.all:
        for p in pipelines:
            if p.long_backfill:
                typer.echo(f"{p.label}: skipped (hours of fetching): use --source to backfill it")
        pipelines = [p for p in pipelines if not p.long_backfill]
    for pipeline in pipelines:
        if queue:
            if len(pipelines) > 1:
                typer.echo(f"{pipeline.label}: ", nl=False)
            _enqueue(pipeline.task(task), **(task_kwargs or {}))
        else:
            _ingest(pipeline, kind, params, body(pipeline.module), header=len(pipelines) > 1)


def _enqueue(task_name: str, **kwargs: object) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    from carney.jobs.app import configure

    job_app = configure(_settings())
    try:
        with job_app.open():
            job_id = job_app.tasks[task_name].defer(triggered_by="cli", **kwargs)
    except AlreadyEnqueued:
        typer.echo("already queued")
        return
    typer.echo(f"queued job {job_id}")


@ingest_app.command("backfill")
def ingest_backfill(
    since: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="First day (default: start_date)")
    ] = None,
    until: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="Last day (default: today)")
    ] = None,
    force: Annotated[
        bool, typer.Option(help="Reload data sets already loaded, replacing their rows")
    ] = False,
    source: SourceOption = Source.all,
    queue: QueueOption = False,
) -> None:
    """Load history: the SEC's bulk data sets, then filing by filing after the latest one."""
    start = since.date() if since else None
    end = until.date() if until else None
    _run_each(
        source,
        kind="backfill",
        task="backfill",
        params={"since": str(start), "until": str(end), "force": force},
        body=lambda m: lambda ctx, run: m.backfill(ctx, run, start=start, end=end, force=force),
        queue=queue,
        task_kwargs={
            "since": start.isoformat() if start else None,
            "until": end.isoformat() if end else None,
            "force": force,
        },
    )


@ingest_app.command("bootstrap")
def ingest_bootstrap(
    source: Annotated[
        Source,
        typer.Option(
            help="insider (the last N days), 13f (the last N months), 13dg or 144 (the last N "
            "days), house or senate (this year)"
        ),
    ] = Source.insider,
    days: Annotated[
        int | None,
        typer.Option(
            help="Forms 3/4/5 (default 30), 13D/G or 144 (default: from config): days back"
        ),
    ] = None,
    months: Annotated[
        int | None, typer.Option(help="13F: months back from today (default: from config)")
    ] = None,
    queue: QueueOption = False,
) -> None:
    """Load recent filings, newest first (done automatically on first start)."""
    if source == Source.all:
        raise typer.BadParameter(
            "choose insider, 13f, 13dg, 144, house or senate", param_hint="--source"
        )
    if source in (Source.house, Source.senate):
        _run_each(
            source,
            kind="bootstrap",
            task="bootstrap",
            params={},
            body=lambda m: m.bootstrap,
            queue=queue,
        )
        return
    if source == Source.insider:
        days = days or 30
        _run_each(
            source,
            kind="bootstrap",
            task="bootstrap",
            params={"days": days},
            body=lambda m: lambda ctx, run: m.bootstrap(ctx, run, days=days),
            queue=queue,
        )
        return
    if source in (Source.schedule13, Source.form144):
        _run_each(
            source,
            kind="bootstrap",
            task="bootstrap",
            params={"days": days},
            body=lambda m: lambda ctx, run: m.bootstrap(ctx, run, days=days),
            queue=queue,
            task_kwargs={"days": days},
        )
        return
    _run_each(
        source,
        kind="bootstrap",
        task="bootstrap",
        params={"months": months},
        body=lambda m: lambda ctx, run: m.bootstrap(ctx, run, months=months),
        queue=queue,
        task_kwargs={"months": months},
    )


@ingest_app.command("latest")
def ingest_latest(source: SourceOption = Source.all, queue: QueueOption = False) -> None:
    """Load new filings from EDGAR's latest-filings feed (the hourly job)."""
    _run_each(source, kind="hourly", task="hourly", params={}, body=lambda m: m.hourly, queue=queue)


@ingest_app.command("catch-up")
def ingest_catch_up(source: SourceOption = Source.all, queue: QueueOption = False) -> None:
    """Read the daily indexes since the last pass and retry failed fetches (the nightly job)."""
    _run_each(
        source, kind="nightly", task="nightly", params={}, body=lambda m: m.nightly, queue=queue
    )


@ingest_app.command("reparse")
def ingest_reparse(
    accession: Annotated[
        list[str] | None, typer.Option(help="Re-parse this filing (repeatable)")
    ] = None,
    failed: Annotated[bool, typer.Option(help="Re-parse documents that failed")] = True,
    outdated: Annotated[
        bool, typer.Option(help="Re-parse filings parsed by an older parser version")
    ] = False,
    source: SourceOption = Source.all,
    queue: QueueOption = False,
) -> None:
    """Parse archived filings again, without downloading them (ING-7)."""
    params = {"accessions": accession, "failed": failed, "outdated": outdated}
    _run_each(
        source,
        kind="reparse",
        task="reparse",
        params=params,
        body=lambda m: (
            lambda ctx, run: m.reparse(
                ctx, run, accessions=accession, failed=failed, outdated=outdated
            )
        ),
        queue=queue,
        task_kwargs=params,
    )


@ingest_app.command("retry")
def ingest_retry(
    error_id: Annotated[
        list[int] | None,
        typer.Option("--id", help="Retry this failure (repeatable; default: all unresolved)"),
    ] = None,
    source: SourceOption = Source.all,
    queue: QueueOption = False,
) -> None:
    """Retry failed filings now: fetch them again, or parse the archived copy again."""
    _run_each(
        source,
        kind="retry",
        task="retry",
        params={"error_ids": error_id},
        body=lambda m: lambda ctx, run: m.retry_failures(ctx, run, error_ids=error_id),
        queue=queue,
        task_kwargs={"error_ids": error_id},
    )


@ingest_app.command("cusips")
def ingest_cusips(
    cusip: Annotated[
        list[str] | None,
        typer.Option(help="Look up this CUSIP again (repeatable; default: every pending one)"),
    ] = None,
    retry_not_found: Annotated[
        bool, typer.Option(help="Ask OpenFIGI again about CUSIPs it didn't know")
    ] = False,
    minutes: Annotated[
        float | None, typer.Option(help="Stop after this long (default: openfigi setting)")
    ] = None,
    queue: QueueOption = False,
) -> None:
    """Map 13F CUSIPs to tickers and companies (OpenFIGI, then names); 13F jobs also do this."""
    cusips = [c.strip().upper() for c in cusip] if cusip else None
    params = {"cusips": cusips, "retry_not_found": retry_not_found, "minutes": minutes}
    if queue:
        _enqueue("carney.cusips.map", **params)
        return
    from carney.db.engine import get_engine
    from carney.net.openfigi import OpenFigiClient
    from carney.sources.identifiers import mapping

    def body(ctx, run) -> None:
        with OpenFigiClient.from_settings(ctx.settings, get_engine()) as figi:
            mapping.map_cusips(
                ctx, run, figi, cusips=cusips, retry_not_found=retry_not_found, minutes=minutes
            )

    _ingest(_Pipeline(mapping, "carney.cusips.", "CUSIPs"), "map", params, body, header=False)


def _congress(source: str, kind: str, params: dict, body: Callable[..., None]) -> None:
    """Run a Congress pipeline in this process (no SEC User-Agent needed)."""
    from carney.db.engine import get_engine
    from carney.ingest.runs import RunCancelled, start_run
    from carney.sources.congress.context import open_congress

    settings = _settings()
    engine = get_engine()
    try:
        with (
            open_congress(settings, engine) as ctx,
            start_run(engine, source=source, kind=kind, triggered_by="cli", params=params) as run,
        ):
            body(ctx, run)
    except (KeyboardInterrupt, RunCancelled):
        typer.secho("stopped; run the command again to resume", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(130) from None
    typer.echo(json.dumps(run.stats, indent=2, sort_keys=True, default=str))


@ingest_app.command("members")
def ingest_members(queue: QueueOption = False) -> None:
    """Load members of Congress, their terms and committees (the daily jobs do it weekly)."""
    if queue:
        _enqueue("carney.congress.members")
        return
    from carney.sources.congress import members

    _congress(members.SOURCE, "refresh", {}, members.refresh)


@rebuild_app.command("13f")
def rebuild_13f(
    quarter: Annotated[
        list[datetime] | None,
        typer.Option(
            formats=["%Y-%m-%d"],
            help="Any day of a quarter to rebuild (repeatable; default: the quarters that changed)",
        ),
    ] = None,
    everything: Annotated[bool, typer.Option("--all", help="Rebuild every quarter")] = False,
    queue: QueueOption = False,
) -> None:
    """Rebuild 13F changes quarter over quarter, unit checks and summaries (the 13F jobs do this
    after loading)."""
    from carney.sources.sec.form13f.model import quarter_end

    quarters = sorted({quarter_end(q.date()) for q in quarter}) if quarter else None
    params = {
        "quarters": [q.isoformat() for q in quarters] if quarters else None,
        "everything": everything,
    }
    if queue:
        _enqueue("carney.sec.form13f_rebuild", **params)
        return
    from carney.sources.sec.form13f import ingest as form13f

    def body(ctx, run) -> None:
        form13f.rebuild_derived(ctx, run, quarters=quarters, everything=everything)

    _ingest(
        _Pipeline(form13f, "carney.sec.form13f_", "Form 13F"), "rebuild", params, body, header=False
    )


@ingest_app.command("prices")
def ingest_prices(
    ticker: Annotated[
        list[str] | None,
        typer.Option(help="Update this ticker only (repeatable; default: every due security)"),
    ] = None,
    full: Annotated[bool, typer.Option(help="Fetch whole histories again, replacing them")] = False,
    queue: QueueOption = False,
) -> None:
    """Fetch daily prices, splits and dividends (the nightly job after the US close)."""
    from carney.sources.prices.tickers import sec_symbol

    tickers = [sec_symbol(t) for t in ticker] if ticker else None
    if queue:
        _enqueue("carney.prices.update", tickers=tickers, full=full)
        return
    from carney.db.engine import get_engine
    from carney.ingest.runs import RunCancelled, start_run
    from carney.sources.prices import ingest as prices

    settings = _settings()
    settings.sec.require_user_agent()  # SEC's ticker list is fetched first
    engine = get_engine()
    try:
        with (
            prices.open_prices(settings, engine) as ctx,
            start_run(
                engine,
                source=prices.SOURCE,
                kind="update",
                triggered_by="cli",
                params={"tickers": tickers, "full": full},
            ) as run,
        ):
            prices.update_prices(ctx, run, tickers=tickers, full=full)
    except (KeyboardInterrupt, RunCancelled):
        typer.secho("stopped; run the command again to continue", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(130) from None
    typer.echo(json.dumps(run.stats, indent=2, sort_keys=True, default=str))


def _param_value(raw: str) -> object:
    """A --param value: JSON when it parses (numbers, true, lists), else the text."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


@backtest_app.command("strategies")
def backtest_strategies() -> None:
    """List the strategies and their parameters."""
    from carney.backtest import runner

    for name, cls in sorted(runner.strategies(_settings()).items()):
        typer.secho(f"{name}: {cls.title}", bold=True)
        typer.echo(f"  {cls.description}")
        for field, info in cls.Params.model_fields.items():
            default = (
                ""
                if info.is_required()
                else f" (default {info.get_default(call_default_factory=True)!r})"
            )
            typer.echo(f"  --param {field}=...{default}")


@backtest_app.command("run")
def backtest_run(
    strategy: Annotated[
        str, typer.Argument(help="Strategy name (see `carney backtest strategies`)")
    ],
    param: Annotated[
        list[str] | None,
        typer.Option(
            "--param",
            "-p",
            help="A parameter as name=value (repeatable); values are JSON when they parse",
        ),
    ] = None,
    queue: QueueOption = False,
) -> None:
    """Run a backtest here, or queue it for the worker, and record it."""
    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from carney.backtest import runner
    from carney.db.engine import get_engine
    from carney.db.models import StrategyRun
    from carney.ingest.runs import RunCancelled

    settings = _settings()
    params: dict[str, object] = {}
    for item in param or []:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise typer.BadParameter(f"expected name=value, got {item!r}", param_hint="--param")
        params[key.strip()] = _param_value(value)
    found = runner.strategies(settings).get(strategy)
    if found is not None:
        params = runner.text_lists(found, params)
    engine = get_engine()
    with Session(engine) as session:
        try:
            run = runner.create_run(session, settings, strategy, params, triggered_by="cli")
        except runner.UnknownStrategyError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(2) from None
        except ValidationError as exc:
            typer.secho(f"bad parameters: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(2) from None
        session.commit()
        run_id = run.id
    if queue:
        from carney.jobs.app import configure

        job_app = configure(settings)
        with job_app.open():
            job_id = job_app.tasks[runner.TASK].defer(run_id=run_id, triggered_by="cli")
        with Session(engine) as session:
            session.execute(
                update(StrategyRun).where(StrategyRun.id == run_id).values(job_id=job_id)
            )
            session.commit()
        typer.echo(f"queued backtest {run_id} (job {job_id})")
        return
    typer.echo(f"running backtest {run_id}")
    try:
        status = runner.execute(engine, settings, run_id)
    except (KeyboardInterrupt, RunCancelled):
        typer.secho("cancelled", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(130) from None
    _show_run(run_id)
    if status != runner.SUCCEEDED:
        raise typer.Exit(1)


def _show_run(run_id: int) -> None:
    from sqlalchemy.orm import Session

    from carney.backtest import runner
    from carney.db.engine import get_engine
    from carney.db.models import StrategyRun

    with Session(get_engine()) as session:
        run = session.get(StrategyRun, run_id)
        if run is None:
            typer.secho(f"no backtest {run_id}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        tried = runner.attempts(session, [run_id]).get(run_id)
        out = {
            "id": run.id,
            "strategy": run.strategy,
            "status": run.status,
            "error": run.error,
            "period": [str(run.start), str(run.end)],
            "holdout_from": str(run.holdout_from) if run.holdout_from else None,
            "params": run.params,
            "metrics": run.metrics,
            "bias": run.bias,
            "attempts": {"variants": tried.variants, "runs": tried.runs} if tried else None,
        }
    typer.echo(json.dumps(out, indent=2, sort_keys=True, default=str))
    if tried and tried.variants > 1:
        typer.secho(
            f"{tried.variants} variants of {run.strategy} were tried on overlapping periods: "
            "the best of many tries is likely luck.",
            fg=typer.colors.YELLOW,
        )


@backtest_app.command("show")
def backtest_show(run_id: Annotated[int, typer.Argument(help="Backtest id")]) -> None:
    """Print a backtest's parameters, report and bias report as JSON."""
    _settings()
    _show_run(run_id)


@backtest_app.command("list")
def backtest_list(
    strategy: Annotated[str | None, typer.Option(help="Only this strategy")] = None,
    limit: Annotated[int, typer.Option(help="Most recent runs shown")] = 50,
) -> None:
    """The attempt log: recent runs with their status and headline result."""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from carney.backtest import runner
    from carney.db.engine import get_engine
    from carney.db.models import StrategyRun

    _settings()
    with Session(get_engine()) as session:
        stmt = select(StrategyRun).order_by(StrategyRun.id.desc()).limit(limit)
        if strategy:
            stmt = stmt.where(StrategyRun.strategy == strategy)
        runs = list(session.scalars(stmt))
        tried = runner.attempts(session, [r.id for r in runs]) if runs else {}
        for r in runs:
            total = ((r.metrics.get("periods") or {}).get("full") or {}).get("total_return")
            result = f"{total:+.1%}" if isinstance(total, int | float) else ""
            variants = tried[r.id].variants if r.id in tried else 0
            typer.echo(
                f"{r.id:>6}  {r.strategy:<20} {r.status:<10} {r.start} to {r.end or '...'}  "
                f"{result:>8}  variants tried: {variants}"
            )


@app.command()
def openapi(
    output: Annotated[
        Path | None, typer.Option(help="Write to this file instead of stdout")
    ] = None,
) -> None:
    """Print the API's OpenAPI schema (used to generate the UI's TypeScript types)."""
    from carney.api.app import create_app

    schema = create_app(Settings()).openapi()
    text = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    if output:
        output.write_text(text)
    else:
        typer.echo(text, nl=False)


@auth_app.command("hash-password")
def hash_password() -> None:
    """Create a password hash for server.password_hash (needed when the UI is exposed)."""
    from carney.api.auth import hash_password as _hash

    password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(password) < 10:
        typer.secho("Use at least 10 characters.", fg=typer.colors.RED)
        raise typer.Exit(1)
    typer.echo(_hash(password))


def main() -> None:
    try:
        app()
    except (ConfigError, ValidationError) as exc:
        typer.secho(f"configuration error: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(2)
