"""Reviewing and overriding CUSIP mappings through the API (ID-4)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import CusipMap, CusipOverride, Issuer, Quarter13F, Security
from tests.support import VALID_UA

pytestmark = pytest.mark.db

Q2 = date(2026, 6, 30)


def mapping(cusip: str, status: str, value: int, **extra) -> CusipMap:
    return CusipMap(
        cusip=cusip,
        status=status,
        value=value,
        holders=3,
        first_quarter=Q2,
        last_quarter=Q2,
        **extra,
    )


@pytest.fixture
def client(clean_db: Engine, tmp_path: Path) -> TestClient:
    with Session(clean_db) as session:
        caesars = Issuer(cik="0001590895", name="Caesars Entertainment, Inc.", name_as_of=Q2)
        session.add(caesars)
        session.flush()
        session.add(Security(ticker="CZR", issuer_id=caesars.id, ticker_source="test"))
        session.add(Quarter13F(quarter=Q2))
        session.add_all(
            [
                mapping("12769G100", "not_found", 900, name="CAESARS ENTERTAINMENT INC NE"),
                mapping("02156K103", "mapped", 500, ticker="OPTU", confidence="low", source="name"),
                mapping("00370M103", "mapped", 800, ticker="ABVX", confidence="high"),
                mapping("37940XAU6", "unlisted", 100, note="delisted", name="GLOBAL PMTS INC"),
                mapping("BADCUSIP1", "invalid", 50),
            ]
        )
        session.commit()
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    return TestClient(create_app(settings, engine=clean_db))


def cusips(page: dict) -> list[str]:
    return [item["cusip"] for item in page["items"]]


def test_review_lists_the_doubtful_most_valuable_first(client: TestClient) -> None:
    page = client.get("/api/cusips").json()
    assert cusips(page) == ["12769G100", "02156K103", "37940XAU6", "BADCUSIP1"]
    assert page["total"] == 4
    every = client.get("/api/cusips", params={"view": "all", "limit": 2}).json()
    assert (cusips(every), every["total"]) == (["12769G100", "00370M103"], 5)
    assert cusips(client.get("/api/cusips", params={"q": "caesars"}).json()) == ["12769G100"]
    low = client.get("/api/cusips", params={"view": "all", "confidence": "low"}).json()
    assert cusips(low) == ["02156K103"]
    by_cusip = client.get("/api/cusips", params={"sort": "cusip", "order": "asc"}).json()
    assert cusips(by_cusip)[0] == "02156K103"
    assert client.get("/api/cusips", params={"view": "everything"}).status_code == 422


def test_override_applies_now_and_leaves_review(client: TestClient, clean_db: Engine) -> None:
    response = client.put(
        "/api/cusips/12769g100/override", json={"ticker": "czr", "note": "checked on EDGAR"}
    )
    assert response.status_code == 200, response.text
    found = response.json()
    assert (found["status"], found["ticker"], found["source"], found["confidence"]) == (
        "mapped",
        "CZR",
        "manual",
        "high",
    )
    # Without SEC's ticker list (none fetched yet) the ticker alone names no company: the
    # operator gives the CIK too.
    assert found["override"]["ticker"] == "CZR"
    found = client.put(
        "/api/cusips/12769G100/override", json={"ticker": "CZR", "issuer_cik": "1590895"}
    ).json()
    assert found["issuer"]["cik"] == "0001590895"
    assert found["linked"] is True
    with Session(clean_db) as session:
        assert session.get(Quarter13F, Q2).dirty_at is not None
    assert "12769G100" not in cusips(client.get("/api/cusips").json())
    assert cusips(client.get("/api/cusips", params={"view": "overrides"}).json()) == ["12769G100"]

    gone = client.delete("/api/cusips/12769G100/override")
    assert gone.status_code == 200
    assert (gone.json()["status"], gone.json()["ticker"], gone.json()["override"]) == (
        "pending",
        None,
        None,
    )
    assert client.delete("/api/cusips/12769G100/override").status_code == 404


def test_no_listed_security(client: TestClient, clean_db: Engine) -> None:
    found = client.put(
        "/api/cusips/37940XAU6/override", json={"no_security": True, "note": "a convertible"}
    ).json()
    assert (found["status"], found["source"], found["note"]) == (
        "unlisted",
        "manual",
        "a convertible",
    )
    with Session(clean_db) as session:
        assert session.scalar(select(CusipOverride.no_security)) is True


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"no_security": True, "ticker": "CZR"},
        {"ticker": "NOT A TICKER"},
        {"issuer_cik": "12345678901"},
    ],
)
def test_bad_overrides(client: TestClient, body: dict) -> None:
    assert client.put("/api/cusips/12769G100/override", json=body).status_code == 422


def test_unknown_cusips(client: TestClient) -> None:
    assert client.get("/api/cusips/999999999").status_code == 404
    assert client.put("/api/cusips/999999999/override", json={"ticker": "CZR"}).status_code == 404
