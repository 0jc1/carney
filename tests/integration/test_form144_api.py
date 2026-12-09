"""Form 144 notices through the API (UI-2, UI-6, UI-7): by company and seller, status filters
(the "no Form 4 yet" screener), CSV, detail with matched sales, and chart markers."""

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
from carney.api.routers import form144 as form144_router
from carney.api.routers import prices as prices_router
from carney.config import Settings
from carney.sources.sec.form144.loader import load_notice
from carney.sources.sec.form144.model import Notice144, SaleLine
from carney.sources.sec.ownership.loader import load_filings
from tests.support import make_filing

pytestmark = pytest.mark.db

ISSUER = "0000000001"
OTHER = "0000000002"
SELLER = "0000000101"
DAY = date(2025, 3, 3)
TODAY = DAY + timedelta(days=60)


def _acc(n: int) -> str:
    return f"0000000999-25-{n:06d}"


def notice(
    n: int,
    filed: date,
    *,
    shares: str = "1000",
    value: str = "20000",
    issuer: str = ISSUER,
    seller: str | None = SELLER,
    name: str = "Jane Doe",
    form: str = "144",
    previous: str | None = None,
) -> Notice144:
    return Notice144(
        accession=_acc(n),
        form_type=form,
        filed_date=filed,
        accepted_at=datetime(filed.year, filed.month, filed.day, 16, n, tzinfo=UTC),
        issuer_cik=issuer,
        issuer_name="Test Co" if issuer == ISSUER else "Other Inc",
        seller_name=name,
        seller_cik=seller,
        relationships=["Officer"],
        lines=[
            SaleLine(
                class_title="Common",
                broker="Broker LLC",
                shares=Decimal(shares),
                value=Decimal(value),
                outstanding=Decimal(1_000_000),
                approx_sale_date=filed,
                exchange="NASDAQ",
            )
        ],
        previous_accession=previous,
    )


@pytest.fixture
def client(clean_db: Engine, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(form144_router, "_today", lambda: TODAY)
    monkeypatch.setattr(prices_router, "_today", lambda: TODAY)
    with Session(clean_db) as session:
        # Sold in full: 1,000 shares over two Form 4 sales.
        load_notice(session, notice(1, DAY), raw_document_id=None)
        # A larger notice two weeks later, sold in part.
        load_notice(
            session, notice(2, DAY + timedelta(days=14), value="90000"), raw_document_id=None
        )
        # A recent notice with no sale yet, and one in another company long expired.
        load_notice(session, notice(3, TODAY - timedelta(days=3)), raw_document_id=None)
        load_notice(
            session,
            notice(4, DAY - timedelta(days=200), issuer=OTHER, seller=None, name="Rick Roe"),
            raw_document_id=None,
        )
        # An amended notice: only the amendment shows.
        load_notice(session, notice(5, DAY + timedelta(days=20)), raw_document_id=None)
        load_notice(
            session,
            notice(6, DAY + timedelta(days=21), form="144/A", previous=_acc(5), value="50000"),
            raw_document_id=None,
        )
        load_filings(
            session,
            [
                make_filing("F-1", filed=DAY + timedelta(days=1), codes=("S",), shares="600"),
                make_filing("F-2", filed=DAY + timedelta(days=2), codes=("S",), shares="400"),
                make_filing("F-3", filed=DAY + timedelta(days=16), codes=("S",), shares="300"),
            ],
        )
        session.commit()
    return TestClient(create_app(settings, engine=clean_db))


def _accs(page: dict) -> list[str]:
    return [i["accession"] for i in page["items"]]


def test_a_companys_notices(client: TestClient) -> None:
    page = client.get("/api/notices", params={"issuer": ISSUER}).json()
    assert page["total"] == 4
    assert _accs(page) == [_acc(3), _acc(6), _acc(2), _acc(1)]
    by = {i["accession"]: i for i in page["items"]}
    first = by[_acc(1)]
    assert (first["status"], first["matched_shares"], first["sales"], first["match_method"]) == (
        "matched",
        1000.0,
        2,
        "cik",
    )
    assert first["last_sale"] == (DAY + timedelta(days=2)).isoformat()
    assert first["seller"]["cik"] == SELLER
    assert (first["shares"], first["value"], first["broker"]) == (1000.0, 20000.0, "Broker LLC")
    assert (by[_acc(2)]["status"], by[_acc(2)]["matched_shares"]) == ("partial", 300.0)
    assert (by[_acc(3)]["status"], by[_acc(3)]["sales"]) == ("open", 0)
    assert by[_acc(6)]["form_type"] == "144/A"


def test_status_filters_and_the_screener(client: TestClient) -> None:
    def accs(**params) -> list[str]:
        return _accs(client.get("/api/notices", params=params).json())

    assert accs(status="expired") == [_acc(4)]
    assert accs(status="open") == [_acc(3), _acc(6)]
    assert set(accs(status="unmatched")) == {_acc(3), _acc(4), _acc(6)}
    # The screener: no Form 4 yet, filed at least 5 days ago, largest first.
    assert accs(status="open", min_age_days=5, sort="value") == [_acc(6)]
    assert accs(min_value=50000, sort="value") == [_acc(2), _acc(6)]
    assert accs(seller=SELLER, since=(DAY + timedelta(days=10)).isoformat()) == [
        _acc(3),
        _acc(6),
        _acc(2),
    ]
    assert accs(issuer="0000009999") == []


def test_csv(client: TestClient) -> None:
    response = client.get("/api/notices.csv", params={"issuer": ISSUER, "sort": "value"})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    # Equal values: the later filing first.
    assert [r["accession"] for r in rows] == [_acc(2), _acc(6), _acc(3), _acc(1)]
    assert rows[0]["status"] == "partial"
    assert rows[0]["relationships"] == "Officer"


def test_detail_lists_matched_sales(client: TestClient) -> None:
    detail = client.get(f"/api/notices/{_acc(1)}").json()
    assert [s["accession"] for s in detail["matched_sales"]] == ["F-1", "F-2"]
    assert [s["counted"] for s in detail["matched_sales"]] == [600.0, 400.0]
    assert detail["lines"][0]["outstanding"] == 1_000_000.0
    assert client.get(f"/api/notices/{_acc(9)}").status_code == 404
    # A superseded notice still has its page.
    assert client.get(f"/api/notices/{_acc(5)}").json()["form_type"] == "144"


def test_chart_markers(client: TestClient) -> None:
    chart = client.get(f"/api/issuers/{ISSUER}/chart").json()
    events = [e for e in chart["events"] if e["kind"] == "notice"]
    assert [(e["public_date"], e["status"], e["side"]) for e in events] == [
        (DAY.isoformat(), "matched", "sell"),
        ((DAY + timedelta(days=14)).isoformat(), "partial", "sell"),
        ((DAY + timedelta(days=21)).isoformat(), "open", "sell"),
        ((TODAY - timedelta(days=3)).isoformat(), "open", "sell"),
    ]
    assert events[0]["who"] == "Jane Doe"
    assert events[0]["value"] == 20000.0
