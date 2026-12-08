"""Backtest runs (BT-7, BT-13): queueing, execution, progress, cancelling, the attempt log,
the API and the CLI, with a test strategy of fixed signals."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import Field
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from carney.api.app import create_app
from carney.backtest import runner
from carney.backtest.interface import (
    DataContext,
    Decision,
    EventParams,
    Item,
    Strategy,
    register,
    unregister,
)
from carney.config import Settings
from carney.db.models import RunEquityPoint, RunTrade, StrategyRun
from carney.ingest.runs import RunCancelled
from tests.backtest_support import MONDAY, add_priced, weekdays

pytestmark = pytest.mark.db

DAYS = weekdays(MONDAY, 60)


class FixedParams(EventParams):
    #: Tickers bought, each on the matching public date.
    tickers: list[str] = Field(default_factory=list)
    public: list[date] = Field(default_factory=list)


class Fixed(Strategy):
    name = "test_fixed"
    title = "Fixed signals"
    description = "Buys the given tickers on the given public dates."
    Params = FixedParams
    sources = ("sec-insider",)

    def decisions(self, ctx: DataContext, params: FixedParams) -> Iterable[Decision]:  # type: ignore[override]
        ids = dict(ctx.session.execute(text("SELECT ticker, id FROM security")).all())
        for ticker, public in zip(params.tickers, params.public, strict=True):
            yield Decision(
                public_date=public,
                accepted_at=None,
                kind="open",
                items=(Item(security_id=ids.get(ticker), value=1.0, label=ticker),),
                ref=f"0000000000-25-{ticker}",
            )


@pytest.fixture(autouse=True)
def strategy() -> Iterator[None]:
    register(Fixed)
    yield
    unregister(Fixed.name)


@pytest.fixture
def market(clean_db: Engine) -> Engine:
    with Session(clean_db) as session:
        add_priced(session, "SPY", DAYS, [(100 + i, 100 + i) for i in range(60)])
        add_priced(session, "UP", DAYS, [(10 + i, 10 + i) for i in range(60)])
        add_priced(session, "GONE", DAYS, [(10, 10)] * 8)  # stops after 8 days
        add_priced(session, "NOPX", DAYS, [], status="no_data")
        add_priced(session, "ODD", DAYS, [(5, 5)] * 60, mismatch=True)
        session.commit()
    return clean_db


@pytest.fixture
def client(market: Engine, settings: Settings) -> TestClient:
    return TestClient(create_app(settings, engine=market))


PARAMS = {
    "start": DAYS[0].isoformat(),
    "tickers": ["UP", "GONE", "NOPX", "ODD", "MISSING", "UP"],
    "public": [d.isoformat() for d in (DAYS[1], DAYS[2], DAYS[3], DAYS[3], DAYS[4], DAYS[55])],
    "hold_days": 10,
    "max_positions": 5,
    "benchmarks": ["SPY"],
}


def queue(client: TestClient, **changes) -> int:
    response = client.post(
        "/api/backtests", json={"strategy": "test_fixed", "params": {**PARAMS, **changes}}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_strategies_are_listed_with_their_parameter_schema(client: TestClient) -> None:
    found = {s["name"]: s for s in client.get("/api/backtests/strategies").json()}
    fixed = found["test_fixed"]
    assert fixed["title"] == "Fixed signals"
    props = fixed["parameters"]["properties"]
    assert {"start", "hold_days", "cost_bps", "tickers"} <= set(props)
    assert props["cost_bps"]["default"] == 10.0


def test_a_queued_run_executes_and_reports(
    client: TestClient, market: Engine, settings: Settings
) -> None:
    run_id = queue(client)
    with market.connect() as conn:
        jobs = conn.execute(text("SELECT task_name, args FROM procrastinate_jobs")).all()
    assert [(j.task_name, j.args["run_id"]) for j in jobs] == [(runner.TASK, run_id)]
    queued = client.get(f"/api/backtests/{run_id}").json()
    assert queued["status"] == "queued"

    assert runner.execute(market, settings, run_id) == runner.SUCCEEDED
    run = client.get(f"/api/backtests/{run_id}").json()
    assert run["status"] == "succeeded", run["error"]
    assert run["progress"] == 1
    assert run["end"] == DAYS[-1].isoformat()  # the latest benchmark price
    assert run["snapshot"]["prices"] == DAYS[-1].isoformat()
    assert run["params"]["cost_bps"] == 10.0
    outcomes = run["bias"]["outcomes"]
    assert outcomes["entered"]["count"] == 3  # UP twice, GONE once
    assert outcomes["no_prices"]["count"] == 1
    assert outcomes["price_mismatch"]["count"] == 1
    assert outcomes["unresolved"]["count"] == 1
    assert run["bias"]["exits"] == {"hold": 1, "missing_prices": 1}

    trades = client.get(f"/api/backtests/{run_id}/trades").json()
    assert trades["total"] == 3
    assert [(t["ticker"], t["exit_reason"]) for t in trades["items"]] == [
        ("UP", "hold"),
        ("GONE", "missing_prices"),
        ("UP", "open"),
    ]
    first = trades["items"][0]
    assert first["entry_date"] == DAYS[2].isoformat()
    assert first["days"] == 10
    assert first["ref"] == "0000000000-25-UP"
    by_ret = client.get(
        f"/api/backtests/{run_id}/trades", params={"sort": "ret", "order": "desc", "limit": 1}
    ).json()
    assert by_ret["items"][0]["ticker"] == "UP"
    gone = client.get(f"/api/backtests/{run_id}/trades", params={"q": "gon"}).json()
    assert [t["ticker"] for t in gone["items"]] == ["GONE"]

    curves = client.get(f"/api/backtests/{run_id}/equity").json()
    assert len(curves["dates"]) == 60
    assert [s["name"] for s in curves["series"]] == ["strategy", "SPY"]
    assert curves["series"][0]["values"][0] == 100_000
    spy = curves["series"][1]["values"]
    assert spy[-1] == pytest.approx(100_000 * 159 / 100)
    assert curves["exposure"][0] == 0

    response = client.get(f"/api/backtests/{run_id}/trades.csv")
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0][:3] == ["ticker", "name", "entry_date"]
    assert len(rows) == 4


def test_bad_requests(client: TestClient) -> None:
    assert client.post("/api/backtests", json={"strategy": "nope"}).status_code == 404
    bad = client.post(
        "/api/backtests",
        json={"strategy": "test_fixed", "params": {"hold_days": 0, "surprise": 1}},
    )
    assert bad.status_code == 422
    fields = {e["loc"][-1] for e in bad.json()["detail"]}
    assert fields == {"hold_days", "surprise"}
    ends = client.post(
        "/api/backtests",
        json={"strategy": "test_fixed", "params": {"start": "2025-03-01", "end": "2025-01-01"}},
    )
    assert ends.status_code == 422
    assert client.get("/api/backtests/999").status_code == 404
    assert client.post("/api/backtests/999/cancel").status_code == 404


def test_without_benchmark_prices_the_run_fails_with_a_reason(
    client: TestClient, market: Engine, settings: Settings
) -> None:
    run_id = queue(client, benchmarks=["QQQ"])
    assert runner.execute(market, settings, run_id) == runner.FAILED
    run = client.get(f"/api/backtests/{run_id}").json()
    assert run["status"] == "failed"
    assert "carney ingest prices" in run["error"]


def test_cancelling_a_queued_run(client: TestClient, market: Engine, settings: Settings) -> None:
    run_id = queue(client)
    assert client.post(f"/api/backtests/{run_id}/cancel").status_code == 204
    assert client.get(f"/api/backtests/{run_id}").json()["status"] == "cancelled"
    with market.connect() as conn:
        status = conn.execute(text("SELECT status FROM procrastinate_jobs")).scalar_one()
    assert status == "cancelled"
    assert runner.execute(market, settings, run_id) == "cancelled"  # nothing to do
    assert client.post(f"/api/backtests/{run_id}/cancel").status_code == 409


def test_cancelling_a_running_run(client: TestClient, market: Engine, settings: Settings) -> None:
    run_id = queue(client)
    calls = []

    def stop() -> bool:
        calls.append(1)
        with market.begin() as conn:
            conn.execute(
                update(StrategyRun).where(StrategyRun.id == run_id).values(status="cancelling")
            )
        return False

    with pytest.raises(RunCancelled):
        runner.execute(market, settings, run_id, should_stop=stop)
    assert calls
    run = client.get(f"/api/backtests/{run_id}").json()
    assert run["status"] == "cancelled"
    with Session(market) as session:
        assert session.scalar(select(RunTrade).where(RunTrade.run_id == run_id)) is None


def test_the_job_queue_can_abort_a_run(market: Engine, settings: Settings) -> None:
    with Session(market) as session:
        run = runner.create_run(session, settings, "test_fixed", PARAMS)
        session.commit()
        run_id = run.id
    with pytest.raises(RunCancelled):
        runner.execute(market, settings, run_id, should_stop=lambda: True)
    with Session(market) as session:
        assert session.get(StrategyRun, run_id).status == "cancelled"


def test_the_attempt_log_counts_variants_on_overlapping_periods(
    client: TestClient, market: Engine, settings: Settings
) -> None:
    a = queue(client)
    b = queue(client, capital=5_000)  # same variant: capital doesn't count
    c = queue(client, hold_days=20)  # another variant
    d = queue(client, hold_days=30, start="2030-01-01")  # not overlapping
    e = queue(client, hold_days=40)
    client.post(f"/api/backtests/{e}/cancel")  # cancelled: not an attempt
    page = client.get("/api/backtests").json()
    assert page["total"] == 5
    by_id = {r["id"]: r for r in page["items"]}
    assert [r["id"] for r in page["items"]] == [e, d, c, b, a]
    assert by_id[a]["attempts"] == {"variants": 2, "runs": 3}
    assert by_id[d]["attempts"] == {"variants": 1, "runs": 1}
    assert by_id[a]["variant"] == by_id[b]["variant"] != by_id[c]["variant"]
    assert client.get("/api/backtests", params={"status": "cancelled"}).json()["total"] == 1
    assert client.get("/api/backtests", params={"strategy": "other"}).json()["total"] == 0


def test_stale_runs_fail(market: Engine, settings: Settings) -> None:
    with Session(market) as session:
        run = runner.create_run(session, settings, "test_fixed", PARAMS)
        run.status = "running"
        run.heartbeat_at = text("now() - interval '1 hour'")
        session.commit()
        run_id = run.id
    assert runner.fail_stale(market) == 1
    with Session(market) as session:
        assert session.get(StrategyRun, run_id).status == "failed"


def test_rerunning_replaces_nothing_twice(market: Engine, settings: Settings) -> None:
    with Session(market) as session:
        run = runner.create_run(session, settings, "test_fixed", PARAMS)
        session.commit()
        run_id = run.id
    runner.execute(market, settings, run_id)
    with Session(market) as session:
        points = session.scalar(
            select(text("count(*)"))
            .select_from(RunEquityPoint)
            .where(RunEquityPoint.run_id == run_id)
        )
    assert points == 120  # strategy and SPY


def test_cli_runs_lists_and_shows(market: Engine, settings: Settings, monkeypatch) -> None:
    from carney import cli, config

    monkeypatch.setenv("CARNEY_DATABASE__URL", settings.database.url)
    monkeypatch.setenv("CARNEY_SEC__USER_AGENT", settings.sec.user_agent)
    config.reset_settings_cache()
    from carney.db import engine as engine_module

    monkeypatch.setattr(engine_module, "get_engine", lambda: market)
    cli_runner = CliRunner()
    listed = cli_runner.invoke(cli.app, ["backtest", "strategies"])
    assert listed.exit_code == 0, listed.output
    assert "test_fixed: Fixed signals" in listed.output
    assert "--param hold_days=... (default 60)" in listed.output

    args = [
        "backtest",
        "run",
        "test_fixed",
        "-p",
        'tickers=["UP"]',
        "-p",
        f'public=["{DAYS[1]}"]',
        "-p",
        "benchmarks=SPY",
        "-p",
        f"start={DAYS[0]}",
    ]
    bad = cli_runner.invoke(cli.app, [*args, "-p", "hold_days=0"])
    assert bad.exit_code == 2
    assert "hold_days" in bad.output
    result = cli_runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert '"status": "succeeded"' in result.output
    queued = cli_runner.invoke(cli.app, [*args, "--queue"])
    assert queued.exit_code == 0, queued.output
    assert "queued backtest" in queued.output
    shown = cli_runner.invoke(cli.app, ["backtest", "list"])
    assert "test_fixed" in shown.output
    assert "variants tried: 1" in shown.output
    with Session(market) as session:
        jobs = session.execute(text("SELECT count(*) FROM procrastinate_jobs")).scalar_one()
        queued_run = session.scalars(
            select(StrategyRun).where(StrategyRun.status == "queued")
        ).one()
    assert jobs == 1
    assert queued_run.job_id is not None
    assert cli_runner.invoke(cli.app, ["backtest", "show", "999"]).exit_code == 1


def test_the_report_has_train_holdout_and_yearly_returns(
    client: TestClient, market: Engine, settings: Settings
) -> None:
    run_id = queue(client, holdout_from=DAYS[30].isoformat())
    runner.execute(market, settings, run_id)
    run = client.get(f"/api/backtests/{run_id}").json()
    report = run["metrics"]
    assert report["benchmark"] == "SPY"
    assert report["holdout_from"] == DAYS[30].isoformat()
    periods = report["periods"]
    assert periods["train"]["end"] == DAYS[29].isoformat()
    assert periods["holdout"]["start"] == DAYS[29].isoformat()
    assert periods["full"]["benchmarks"]["SPY"]["total_return"] == pytest.approx(59 / 100)
    assert periods["full"]["trades"] == 2  # closed; the last UP position is still open
    assert periods["full"]["trades_opened"] == 3
    assert report["as_held"] is None
    assert report["costs"] > 0
    assert run["yearly"] == [
        {
            "year": 2025,
            "strategy": pytest.approx(periods["full"]["total_return"]),
            "SPY": pytest.approx(0.59),
        }
    ]
    listed = client.get("/api/backtests").json()["items"][0]
    assert listed["metrics"]["periods"]["full"]["total_return"] == periods["full"]["total_return"]


def test_the_bias_report_counts_unparsed_documents_of_the_run_years(
    client: TestClient, market: Engine, settings: Settings
) -> None:
    with market.begin() as conn:
        for key, resolved in [
            ("0000000001-25-000001", None),
            ("0000000001-25-000002", None),
            ("0000000001-25-000003", "2025-06-01"),  # fixed since
            ("0000000001-19-000001", None),  # another year
            ("not-an-accession", None),
        ]:
            conn.execute(
                text(
                    "INSERT INTO parse_error (source, document_key, stage, error_type, message, "
                    "resolved_at) VALUES ('sec-insider', :key, 'parse', 'X', 'bad', :resolved)"
                ),
                {"key": key, "resolved": resolved},
            )
    run_id = queue(client)
    runner.execute(market, settings, run_id)
    report = client.get(f"/api/backtests/{run_id}").json()["bias"]
    assert report["unparsed"] == {"sec-insider": 2}
    assert report["signals"]["count"] == 6
    assert report["data_skipped"]["count"] == 3
    assert report["exits"] == {"hold": 1, "missing_prices": 1}
    assert report["on_missing_prices"] == "last_price"
    assert "survivorship" in report["notes"][0]
