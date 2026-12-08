"""Returns after the feed's filtered events (AN-5) and the event-filter backtest (BT-2g)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.analytics import events
from carney.api.app import create_app
from carney.backtest import runner
from carney.config import Settings
from carney.db.models import Issuer
from carney.sources.sec.ownership.loader import load_filings
from tests.backtest_support import add_priced, weekdays
from tests.support import make_filing

pytestmark = pytest.mark.db

START = date(2025, 3, 3)  # a Monday
DAYS = weekdays(START - timedelta(days=7), 60)


def acc(n: int) -> str:
    return f"0000000001-25-{n:06d}"


def at(day: int) -> date:
    return START + timedelta(days=day)


@pytest.fixture
def loaded(clean_db: Engine, settings: Settings) -> Engine:
    with Session(clean_db) as session:
        load_filings(
            session,
            [
                # TST: two purchases (one filing has two of them) and a sale.
                make_filing(acc(1), filed=at(0), codes=("P", "P"), shares="100"),
                make_filing(acc(2), filed=at(7), codes=("P",), shares="1000"),
                make_filing(acc(3), filed=at(2), codes=("S",)),
                # A purchase in a company without prices.
                make_filing(
                    acc(4),
                    filed=at(1),
                    issuer_cik="0000000002",
                    issuer_name="Unpriced Co",
                    ticker="NOPE",
                ),
            ],
        )
        tst = session.scalar(select(Issuer.id).where(Issuer.ticker == "TST"))
        # TST rises a dollar a day from 100; SPY is flat.
        add_priced(session, "SPY", DAYS, [(100.0, 100.0)] * len(DAYS))
        add_priced(
            session,
            "TST",
            DAYS,
            [(100.0 + i, 100.0 + i) for i in range(len(DAYS))],
            issuer_id=tst,
        )
        session.commit()
    return clean_db


@pytest.fixture
def client(loaded: Engine, settings: Settings) -> TestClient:
    settings.prices.benchmarks = ["SPY"]
    return TestClient(create_app(settings, engine=loaded))


def price_on(day: date) -> float:
    return 100.0 + DAYS.index(day)


def test_returns_after_purchases(client: TestClient) -> None:
    body = client.get(
        "/api/analytics/event-returns",
        params={"trade_type": "open_market_buy", "horizon": [1, 5]},
    ).json()
    assert body["benchmark"] == "SPY"
    assert body["horizons"] == [1, 5]
    # One event per filing: acc 1's two purchases are one.
    assert (body["events"], body["capped"]) == (3, False)
    assert body["outcomes"] == {
        "ok": 2,
        "pending": 0,
        "no_prices": 0,
        "unresolved": 1,
        "mismatch": 0,
    }
    [one, five] = body["summary"]
    assert (one["trade_type"], one["days"], five["days"]) == ("open_market_buy", 1, 5)
    # Filed without an acceptance time: bought at the next day's open, out at the close.
    expected = []
    for filed in (at(0), at(7)):
        entry = filed + timedelta(days=1)
        exit_ = DAYS[DAYS.index(entry) + 4]
        expected.append(price_on(exit_) / price_on(entry) - 1)
    assert five["ret"]["count"] == 2
    assert five["ret"]["mean"] == pytest.approx(sum(expected) / 2, abs=1e-6)
    assert five["ret"]["positive"] == 1.0
    # SPY is flat: the excess is the return.
    assert five["excess"]["mean"] == pytest.approx(five["ret"]["mean"], abs=1e-6)
    # A one-day hold of a stock opening and closing at the same price.
    assert one["ret"]["mean"] == pytest.approx(0.0)


def test_the_events_are_the_feeds(client: TestClient) -> None:
    params = {"trade_type": "open_market_buy", "min_value": 5000}
    feed = client.get("/api/insider/transactions", params=params).json()["items"]
    body = client.get("/api/analytics/event-returns", params=params).json()
    assert body["events"] == len({r["filing"]["accession"] for r in feed}) == 1


def test_trade_types_are_summarized_apart(client: TestClient) -> None:
    body = client.get(
        "/api/analytics/event-returns",
        params={"trade_type": ["open_market_buy", "open_market_sell"], "horizon": 5},
    ).json()
    assert [(s["trade_type"], s["ret"]["count"]) for s in body["summary"]] == [
        ("open_market_buy", 2),
        ("open_market_sell", 1),
    ]


def test_events_past_the_cap_are_left_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "MAX_EVENTS", 2)
    body = client.get(
        "/api/analytics/event-returns", params={"trade_type": "open_market_buy"}
    ).json()
    assert (body["events"], body["capped"], body["max_events"]) == (2, True, 2)
    # The latest are kept: acc 2 (day 7) and the unpriced one (day 1).
    assert body["outcomes"]["ok"] + body["outcomes"]["unresolved"] == 2
    assert body["outcomes"]["unresolved"] == 1


def test_bad_requests(client: TestClient) -> None:
    assert (
        client.get("/api/analytics/event-returns", params={"benchmark": "QQQ"}).status_code == 422
    )
    assert client.get("/api/analytics/event-returns", params={"horizon": 0}).status_code == 422
    bad = client.get(
        "/api/analytics/event-returns", params={"since": "2025-05-01", "until": "2025-01-01"}
    )
    assert bad.status_code == 422


def test_backtesting_an_event_filter(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        run = runner.create_run(
            session,
            settings,
            "event_filter",
            {"start": START.isoformat(), "hold_days": 3, "benchmarks": ["SPY"], "cost_bps": 0},
        )
        session.commit()
        run_id = run.id
    assert runner.execute(loaded, settings, run_id) == runner.SUCCEEDED
    client = TestClient(create_app(settings, engine=loaded))
    report = client.get(f"/api/backtests/{run_id}").json()
    assert report["bias"]["outcomes"]["unresolved"]["count"] == 1
    trades = client.get(f"/api/backtests/{run_id}/trades").json()["items"]
    assert [(t["ticker"], t["entry_date"], t["ref"]) for t in trades] == [
        ("TST", (at(0) + timedelta(days=1)).isoformat(), acc(1)),
        ("TST", (at(7) + timedelta(days=1)).isoformat(), acc(2)),
    ]
