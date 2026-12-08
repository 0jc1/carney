"""Insider clusters from loaded filings (AN-1): exclusions, amendments, joint filings, the
screener (UI-7) and the insider-cluster backtest (BT-2a)."""

from __future__ import annotations

import csv
import dataclasses
import io
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.analytics.clusters import Rule, clusters
from carney.api.app import create_app
from carney.backtest import runner
from carney.config import Settings
from carney.db.models import Issuer
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.ownership.loader import load_filings
from carney.sources.sec.ownership.model import ReportingOwner
from tests.backtest_support import add_priced, weekdays
from tests.support import make_filing

pytestmark = pytest.mark.db

START = date(2025, 3, 3)
DAYS = weekdays(START - timedelta(days=7), 80)
RULE = Rule(min_insiders=3, min_value=250_000, window_days=30, ceo_cfo_value=100_000)


def filing(
    accession: str,
    day: int,
    *owners: ReportingOwner,
    issuer: str = "0000000001",
    ticker: str = "TST",
    shares: str = "10000",
    **kwargs,
):
    f = make_filing(
        accession,
        issuer_cik=issuer,
        issuer_name=f"Company {ticker}",
        ticker=ticker,
        filed=START + timedelta(days=day),
        codes=("P",),
        shares=shares,
        price="10",
        **kwargs,
    )
    return dataclasses.replace(f, owners=list(owners))


def officer(cik: str, title: str = "SVP") -> ReportingOwner:
    return ReportingOwner(cik=cik, name=f"Officer {cik[-3:]}", is_officer=True, officer_title=title)


def director(cik: str) -> ReportingOwner:
    return ReportingOwner(cik=cik, name=f"Director {cik[-3:]}", is_director=True)


def holder(cik: str) -> ReportingOwner:
    return ReportingOwner(cik=cik, name=f"Fund {cik[-3:]}", is_ten_percent_owner=True)


def acc(n: int) -> str:
    return f"0000000001-25-{n:06d}"


@pytest.fixture
def loaded(clean_db: Engine) -> Engine:
    with Session(clean_db) as session:
        load_filings(
            session,
            [
                # TST: three insiders in 20 days, $300k: a cluster completed on day 20.
                filing(acc(1), 0, officer("0000000201")),
                filing(acc(2), 10, director("0000000202")),
                # A 10b5-1 purchase and a 10%-only holder don't count.
                filing(acc(3), 12, officer("0000000203"), aff10b5one=True),
                filing(acc(4), 14, holder("0000000204")),
                filing(acc(5), 20, director("0000000205")),
                # PAIR: a joint filing of two directors counts its $100k once (F4-5): $200k with
                # the next one, so no cluster, though three insiders bought.
                filing(
                    acc(6),
                    0,
                    director("0000000301"),
                    director("0000000302"),
                    issuer="0000000002",
                    ticker="PAIR",
                ),
                filing(acc(7), 3, director("0000000303"), issuer="0000000002", ticker="PAIR"),
                # BOSS: the CEO buys $150k, amended once: counted once, from the amendment's date.
                filing(
                    acc(8),
                    5,
                    officer("0000000401", "President & CEO"),
                    issuer="0000000003",
                    ticker="BOSS",
                    shares="15000",
                ),
                filing(
                    acc(9),
                    7,
                    officer("0000000401", "President & CEO"),
                    issuer="0000000003",
                    ticker="BOSS",
                    shares="15000",
                    form_type="4/A",
                    orig=START + timedelta(days=5),
                ),
            ],
        )
        session.commit()
    return clean_db


def test_clusters_from_filings(loaded: Engine) -> None:
    with Session(loaded) as session:
        found = clusters(session, START, START + timedelta(days=60), RULE)
        tickers = {i.id: i.ticker for i in session.scalars(select(Issuer))}
    assert [(tickers[c.issuer_id], c.public_date, c.trigger) for c in found] == [
        ("BOSS", START + timedelta(days=7), "ceo_cfo"),
        ("TST", START + timedelta(days=20), "insiders"),
    ]
    tst = found[1]
    assert (tst.insiders, tst.value) == (3, 300_000)
    assert [e.accession for e in tst.events] == [acc(1), acc(2), acc(5)]
    boss = found[0]
    assert [e.accession for e in boss.events] == [acc(9)]
    assert boss.value == 150_000


def test_the_rule_can_include_planned_trades_and_ten_percent_holders(loaded: Engine) -> None:
    rule = dataclasses.replace(RULE, include_planned=True, include_ten_percent=True)
    with Session(loaded) as session:
        found = clusters(session, START, START + timedelta(days=60), rule)
    tst = next(c for c in found if c.insiders >= 3 and c.value != 150_000)
    # The fourth purchase (day 12, planned) completes it first: day 10 had only two insiders.
    assert tst.public_date == START + timedelta(days=12)


def test_a_cluster_before_the_range_is_not_listed(loaded: Engine) -> None:
    with Session(loaded) as session:
        found = clusters(session, START + timedelta(days=21), START + timedelta(days=60), RULE)
    assert found == []


@pytest.fixture
def client(loaded: Engine, settings: Settings) -> TestClient:
    return TestClient(create_app(settings, engine=loaded))


def test_the_screener(client: TestClient) -> None:
    params = {"since": START.isoformat(), "until": (START + timedelta(days=60)).isoformat()}
    page = client.get("/api/screeners/insider-clusters", params=params).json()
    assert page["rule"]["min_insiders"] == 3
    assert page["total"] == 2
    tst, boss = page["items"]  # latest first
    assert tst["issuer"]["ticker"] == "TST"
    assert tst["insiders"] == 3
    assert [f["accession"] for f in tst["filings"]] == [acc(1), acc(2), acc(5)]
    assert tst["filings"][0]["buyers"][0]["filer_cik"] == "0000000201"
    assert boss["chiefs"] == ["Officer 401"]
    assert boss["filings"][0]["buyers"][0]["chief"] == ["ceo"]

    stricter = client.get(
        "/api/screeners/insider-clusters", params={**params, "ceo_cfo_value": 0}
    ).json()
    assert [r["issuer"]["ticker"] for r in stricter["items"]] == ["TST"]
    looser = client.get(
        "/api/screeners/insider-clusters", params={**params, "min_insiders": 2, "min_value": 0}
    ).json()
    assert {r["issuer"]["ticker"] for r in looser["items"]} == {"TST", "PAIR", "BOSS"}
    paged = client.get(
        "/api/screeners/insider-clusters", params={**params, "offset": 1, "limit": 1}
    ).json()
    assert [r["issuer"]["ticker"] for r in paged["items"]] == ["BOSS"]

    response = client.get("/api/screeners/insider-clusters.csv", params=params)
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0][:3] == ["public_date", "ticker", "company"]
    assert [r[1] for r in rows[1:]] == ["TST", "BOSS"]
    assert rows[1][-1] == f"{acc(1)} {acc(2)} {acc(5)}"

    bad = client.get(
        "/api/screeners/insider-clusters", params={"since": "2025-05-01", "until": "2025-01-01"}
    )
    assert bad.status_code == 422


def test_the_default_range_is_the_last_90_days(client: TestClient) -> None:
    page = client.get("/api/screeners/insider-clusters").json()
    assert (date.fromisoformat(page["until"]) - date.fromisoformat(page["since"])).days == 90


def test_backtesting_insider_clusters(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        issuers = {i.ticker: i.id for i in session.scalars(select(Issuer))}
        add_priced(session, "SPY", DAYS, [(100, 100)] * 80)
        add_priced(
            session, "TST", DAYS, [(10 + i, 10 + i) for i in range(80)], issuer_id=issuers["TST"]
        )
        session.commit()
        run = runner.create_run(
            session,
            settings,
            "insider_cluster",
            {"start": START.isoformat(), "hold_days": 5, "benchmarks": ["SPY"]},
        )
        session.commit()
        run_id = run.id
    assert runner.execute(loaded, settings, run_id) == runner.SUCCEEDED
    client = TestClient(create_app(settings, engine=loaded))
    report = client.get(f"/api/backtests/{run_id}").json()
    # BOSS has no security: unresolved. TST is bought the day after its cluster (no time).
    assert report["bias"]["outcomes"]["unresolved"]["count"] == 1
    assert report["bias"]["outcomes"]["entered"] == {"count": 1, "value": 300_000}
    assert report["bias"]["unparsed"] == {"sec-insider": 0}
    [trade] = client.get(f"/api/backtests/{run_id}/trades").json()["items"]
    cluster_day = START + timedelta(days=20)
    assert trade["entry_date"] == (cluster_day + timedelta(days=1)).isoformat()
    assert trade["ref"].split() == [acc(5), acc(1), acc(2)]
    # The filings are linked to EDGAR (UI-9).
    assert [f["accession"] for f in trade["filings"]] == [acc(5), acc(1), acc(2)]
    assert all(f["url"] for f in trade["filings"])
    assert trade["ticker"] == "TST"
    assert trade["days"] == 5


def test_an_acceptance_time_before_the_open_enters_the_same_day(
    clean_db: Engine, settings: Settings
) -> None:
    day = START + timedelta(days=2)  # a Wednesday
    early = dataclasses.replace(
        filing(acc(20), 2, officer("0000000501", "CFO"), ticker="EARLY", shares="20000"),
        accepted_at=datetime(day.year, day.month, day.day, 8, tzinfo=EASTERN),
    )
    with Session(clean_db) as session:
        load_filings(session, [early])
        issuer = session.scalars(select(Issuer)).one()
        add_priced(session, "SPY", DAYS, [(100, 100)] * 80)
        add_priced(session, "EARLY", DAYS, [(10, 10)] * 80, issuer_id=issuer.id)
        session.commit()
        run = runner.create_run(
            session,
            settings,
            "insider_cluster",
            {"start": START.isoformat(), "hold_days": 3, "benchmarks": ["SPY"]},
        )
        session.commit()
        run_id = run.id
    runner.execute(clean_db, settings, run_id)
    client = TestClient(create_app(settings, engine=clean_db))
    [trade] = client.get(f"/api/backtests/{run_id}/trades").json()["items"]
    assert trade["entry_date"] == day.isoformat()
