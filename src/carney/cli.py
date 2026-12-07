"""Command-line interface (AD-2)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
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
    on_worker_start(get_engine())
    job_app.run_worker(queues=queue or None, concurrency=concurrency, name="carney-worker")


def _ingest(kind: str, params: dict, body: Callable[..., None]) -> None:
    """Run an SEC Form 3/4/5 pipeline in this process, recorded as an ingest run."""
    from carney.db.engine import get_engine
    from carney.ingest.runs import RunCancelled, start_run
    from carney.sources.sec.context import open_sec
    from carney.sources.sec.ownership import ingest as insider

    settings = _settings()
    settings.sec.require_user_agent()
    engine = get_engine()
    try:
        with (
            open_sec(settings, engine) as ctx,
            start_run(
                engine, source=insider.SOURCE, kind=kind, triggered_by="cli", params=params
            ) as run,
        ):
            body(ctx, run)
    except (KeyboardInterrupt, RunCancelled):
        typer.secho("stopped; run the command again to resume", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(130) from None
    typer.echo(json.dumps(run.stats, indent=2, sort_keys=True, default=str))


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
    queue: QueueOption = False,
) -> None:
    """Load Forms 3/4/5 history: quarterly data sets, then filings after the latest one."""
    start = since.date() if since else None
    end = until.date() if until else None
    if queue:
        _enqueue(
            "carney.sec.insider_backfill",
            since=start.isoformat() if start else None,
            until=end.isoformat() if end else None,
            force=force,
        )
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest(
        "backfill",
        {"since": str(start), "until": str(end), "force": force},
        lambda ctx, run: insider.backfill(ctx, run, start=start, end=end, force=force),
    )


@ingest_app.command("bootstrap")
def ingest_bootstrap(
    days: Annotated[int, typer.Option(help="Days back from today")] = 30,
    queue: QueueOption = False,
) -> None:
    """Load the last N days of Forms 3/4/5, newest first (done automatically on first start)."""
    if queue:
        _enqueue("carney.sec.insider_bootstrap")
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest("bootstrap", {"days": days}, lambda ctx, run: insider.bootstrap(ctx, run, days=days))


@ingest_app.command("latest")
def ingest_latest(queue: QueueOption = False) -> None:
    """Load new Forms 3/4/5 from EDGAR's latest-filings feed (the hourly job)."""
    if queue:
        _enqueue("carney.sec.insider_hourly")
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest("hourly", {}, insider.hourly)


@ingest_app.command("catch-up")
def ingest_catch_up(queue: QueueOption = False) -> None:
    """Read the daily indexes since the last pass and retry failed fetches (the nightly job)."""
    if queue:
        _enqueue("carney.sec.insider_nightly")
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest("nightly", {}, insider.nightly)


@ingest_app.command("reparse")
def ingest_reparse(
    accession: Annotated[
        list[str] | None, typer.Option(help="Re-parse this filing (repeatable)")
    ] = None,
    failed: Annotated[bool, typer.Option(help="Re-parse documents that failed")] = True,
    outdated: Annotated[
        bool, typer.Option(help="Re-parse filings parsed by an older parser version")
    ] = False,
    queue: QueueOption = False,
) -> None:
    """Parse archived Forms 3/4/5 again, without downloading them (ING-7)."""
    if queue:
        _enqueue(
            "carney.sec.insider_reparse", accessions=accession, failed=failed, outdated=outdated
        )
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest(
        "reparse",
        {"accessions": accession, "failed": failed, "outdated": outdated},
        lambda ctx, run: insider.reparse(
            ctx, run, accessions=accession, failed=failed, outdated=outdated
        ),
    )


@ingest_app.command("retry")
def ingest_retry(
    error_id: Annotated[
        list[int] | None,
        typer.Option("--id", help="Retry this failure (repeatable; default: all unresolved)"),
    ] = None,
    queue: QueueOption = False,
) -> None:
    """Retry failed Forms 3/4/5 now: fetch them again, or parse the archived copy again."""
    if queue:
        _enqueue("carney.sec.insider_retry", error_ids=error_id)
        return
    from carney.sources.sec.ownership import ingest as insider

    _ingest(
        "retry",
        {"error_ids": error_id},
        lambda ctx, run: insider.retry_failures(ctx, run, error_ids=error_id),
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
