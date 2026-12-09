"""5% holders through the API (UI-1, UI-2, UI-6, UI-7): stakes by company and holder, each
holder's history in a company (13D-3), the feed and activist screener, CSV, filing detail, the
holder page, holder search and chart markers."""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.sources.sec.schedule13.loader import load_stake
from carney.sources.sec.schedule13.model import HIGH, LOW, TEXT, XML, StakeFiling, StakePerson
from tests.backtest_support import add_priced, weekdays

pytestmark = pytest.mark.db

TARGET = "0000000222"
OTHER = "0000000444"
RAIDER = "0000000111"
INDEX = "0000000333"
DAY = date(2025, 3, 3)


def _acc(n: int) -> str:
    return f"0000000111-25-{n:06d}"


def stake(
    n: int,
    form: str,
    filed: date,
    *,
    percent: str | None,
    filer: str = RAIDER,
    filer_name: str = "Raider Capital LP",
    issuer: str = TARGET,
    confidence: str = HIGH,
    purpose: str | None = None,
    event: date | None = None,
) -> StakeFiling:
    people = [
        StakePerson(
            row_no=1,
            name=filer_name,
            cik=filer,
            shares=Decimal(1_000_000),
            percent=None if percent is None else Decimal(percent),
        ),
        StakePerson(
            row_no=2, name="Raider GP LLC", shares=Decimal(900_000), percent=Decimal("4.0")
        ),
    ]
    return StakeFiling(
        accession=_acc(n),
        form_type=form,
        filed_date=filed,
        accepted_at=datetime(filed.year, filed.month, filed.day, 21, n % 60, tzinfo=UTC),
        issuer_cik=issuer,
        issuer_name="Target Corp" if issuer == TARGET else "Other Inc",
        filer_cik=filer,
        filer_name=filer_name,
        method=XML if confidence == HIGH else TEXT,
        confidence=confidence,
        cusip="87612E106",
        class_title="Common Stock",
        amendment_no=1 if form.endswith("/A") else None,
        event_date=event,
        purpose=purpose,
        persons=people,
    )


@pytest.fixture
def client(clean_db: Engine, settings: Settings) -> TestClient:
    filings = [
        # The raider: passive, then larger, then a 13D, then smaller.
        stake(1, "SCHEDULE 13G", DAY, percent="5.2"),
        stake(2, "SCHEDULE 13G/A", DAY + timedelta(days=30), percent="6.1"),
        stake(
            3,
            "SCHEDULE 13D",
            DAY + timedelta(days=45),
            percent="8.0",
            purpose="The Reporting Persons intend to seek board representation. " * 20,
            event=DAY + timedelta(days=40),
        ),
        stake(4, "SCHEDULE 13D/A", DAY + timedelta(days=60), percent="6.5"),
        # An index fund: one passive stake.
        stake(
            5,
            "SC 13G",
            DAY + timedelta(days=10),
            percent="9.9",
            filer=INDEX,
            filer_name="Index Fund Advisors",
        ),
        # The raider elsewhere: a first 13D, read from an old text filing.
        stake(
            6,
            "SC 13D",
            DAY + timedelta(days=20),
            percent="12.0",
            issuer=OTHER,
            confidence=LOW,
        ),
    ]
    with Session(clean_db) as session:
        for f in filings:
            load_stake(session, f, raw_document_id=None)
        session.commit()
    return TestClient(create_app(settings, engine=clean_db))


def _accs(page: dict) -> list[str]:
    return [i["accession"] for i in page["items"]]


def test_a_companys_holders(client: TestClient) -> None:
    page = client.get(
        "/api/stakes", params={"issuer": TARGET, "latest": True, "sort": "percent"}
    ).json()
    assert page["total"] == 2
    index, raider = page["items"]
    assert (index["holder"]["name"], index["percent"], index["schedule"]) == (
        "Index Fund Advisors",
        9.9,
        "13G",
    )
    # The raider's latest: a 13D amendment, down from 8% to 6.5%.
    assert (raider["accession"], raider["form_type"], raider["amendment_no"]) == (
        _acc(4),
        "SCHEDULE 13D/A",
        1,
    )
    assert (raider["percent"], raider["prev_percent"], raider["prev_schedule"]) == (6.5, 8.0, "13D")
    assert (raider["seq"], raider["chain_length"]) == (4, 4)
    # The group's stake is the largest reporting person's.
    assert (raider["shares"], raider["persons"]) == (1_000_000, 2)
    assert raider["url"].endswith(f"{_acc(4)}-index.htm")


def test_a_chain_oldest_first(client: TestClient) -> None:
    key = f"{RAIDER}:{TARGET}"
    page = client.get("/api/stakes", params={"chain": key, "order": "asc"}).json()
    assert _accs(page) == [_acc(1), _acc(2), _acc(3), _acc(4)]
    assert [i["percent"] for i in page["items"]] == [5.2, 6.1, 8.0, 6.5]
    assert page["items"][2]["event_date"] == (DAY + timedelta(days=40)).isoformat()
    # Item 4 is cut to an excerpt.
    assert page["items"][2]["purpose"].endswith("…")
    assert len(page["items"][2]["purpose"]) <= 401


def test_feed_and_activist_screener(client: TestClient) -> None:
    feed = client.get("/api/stakes").json()
    assert feed["total"] == 6
    assert _accs(feed)[0] == _acc(4)
    # New 13Ds, and 13Ds after 13Gs.
    activist = client.get("/api/stakes", params={"kind": "activist"}).json()
    assert sorted(_accs(activist)) == [_acc(3), _acc(6)]
    # Sure numbers only: the old text filing goes.
    sure = client.get("/api/stakes", params={"kind": "activist", "confidence": "high"}).json()
    assert _accs(sure) == [_acc(3)]
    new = client.get("/api/stakes", params={"kind": "new"}).json()
    assert sorted(_accs(new)) == [_acc(1), _acc(5), _acc(6)]
    since = client.get(
        "/api/stakes", params={"since": (DAY + timedelta(days=40)).isoformat(), "min_percent": 7}
    ).json()
    assert _accs(since) == [_acc(3)]
    changes = client.get("/api/stakes", params={"issuer": TARGET, "sort": "change"}).json()
    # New stakes count as up from zero.
    assert _accs(changes)[:2] == [_acc(5), _acc(1)]
    assert client.get("/api/stakes", params={"issuer": "999"}).json() == {"items": [], "total": 0}
    assert client.get("/api/stakes", params={"bogus": 1}).status_code == 422


def test_csv(client: TestClient) -> None:
    response = client.get("/api/stakes.csv", params={"holder": RAIDER, "order": "asc"})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [r["accession"] for r in rows] == [_acc(1), _acc(6), _acc(2), _acc(3), _acc(4)]
    assert rows[-1]["prev_percent"] == "8.0000"
    assert rows[1]["confidence"] == "low"


def test_filing_detail(client: TestClient) -> None:
    detail = client.get(f"/api/stakes/{_acc(3)}").json()
    assert detail["purpose_full"].count("board representation") == 20
    assert [p["name"] for p in detail["reporting_persons"]] == [
        "Raider Capital LP",
        "Raider GP LLC",
    ]
    assert client.get("/api/stakes/0000000000-25-000000").status_code == 404


def test_holder_page_and_search(client: TestClient) -> None:
    holder = client.get(f"/api/holders/{int(RAIDER)}").json()
    assert (holder["name"], holder["filings"], holder["companies"], holder["schedule_13d"]) == (
        "Raider Capital LP",
        5,
        2,
        3,
    )
    assert holder["last_public"] == (DAY + timedelta(days=60)).isoformat()
    assert client.get("/api/holders/999").status_code == 404
    hits = client.get("/api/search", params={"q": "raider"}).json()["holders"]
    assert [(h["name"], h["companies"]) for h in hits] == [("Raider Capital LP", 2)]
    # Not an insider: no Form 3, 4 or 5.
    assert client.get("/api/search", params={"q": "raider"}).json()["filers"] == []


def test_chart_markers(client: TestClient, clean_db: Engine) -> None:
    with Session(clean_db) as session:
        from carney.db.models import Issuer

        issuer = session.query(Issuer).filter_by(cik=TARGET).one()
        issuer.ticker = "TGT"
        days = weekdays(DAY, 80)
        add_priced(session, "TGT", days, [(10.0, 10.0)] * len(days), issuer_id=issuer.id)
        session.commit()
    events = [
        e
        for e in client.get(f"/api/issuers/{TARGET}/chart").json()["events"]
        if e["kind"] == "stake"
    ]
    assert [(e["who"], e["schedule"], e["percent"], e["side"]) for e in events] == [
        ("Raider Capital LP", "13G", 5.2, "buy"),
        ("Index Fund Advisors", "13G", 9.9, "buy"),
        ("Raider Capital LP", "13G", 6.1, "buy"),
        ("Raider Capital LP", "13D", 8.0, "buy"),
        ("Raider Capital LP", "13D", 6.5, "sell"),
    ]
    # Plotted at the event, which the filing reports later.
    assert events[3]["date"] == (DAY + timedelta(days=40)).isoformat()
    assert events[3]["public_date"] == (DAY + timedelta(days=45)).isoformat()


def test_an_amendment_first_in_its_chain_is_not_new(client: TestClient, clean_db: Engine) -> None:
    """Filings made before coverage starts aren't loaded: a chain whose first loaded filing is an
    amendment didn't start then."""
    late = stake(
        7,
        "SCHEDULE 13D/A",
        DAY + timedelta(days=70),
        percent="7.0",
        filer="0000000555",
        filer_name="Old Hand Partners",
    )
    with Session(clean_db) as session:
        load_stake(session, late, raw_document_id=None)
        session.commit()
    assert _acc(7) not in _accs(client.get("/api/stakes", params={"kind": "new"}).json())
    assert _acc(7) not in _accs(client.get("/api/stakes", params={"kind": "activist"}).json())
    found = client.get("/api/stakes", params={"holder": "555"}).json()["items"][0]
    assert (found["seq"], found["prev_percent"]) == (1, None)
    events = client.get(f"/api/issuers/{TARGET}/chart").json()["events"]
    assert [e["side"] for e in events if e["who"] == "Old Hand Partners"] in ([None], [])
