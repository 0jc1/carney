"""Command-line interface (AD-2)."""

from __future__ import annotations

import json
import sys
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
app.add_typer(db_app, name="db")
app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")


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
    from carney.jobs.app import configure

    settings = _settings()
    settings.sec.require_user_agent()  # ING-4: refuse to start without a contact email
    if migrate:
        _migrate(settings)
    job_app = configure(settings)
    job_app.run_worker(queues=queue or None, concurrency=concurrency, name="carney-worker")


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
