"""Reviewing and overriding what reported assets are, through the API (ID-4)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import CongressAssetMap, Issuer, Security
from tests.support import VALID_UA

pytestmark = pytest.mark.db

QQQ = "N:INVESCO QQQ"
FUND = "N:SMASH CAPITAL FUND II LP"


@pytest.fixture
def client(clean_db: Engine, tmp_path: Path) -> TestClient:
    with Session(clean_db) as session:
        nvidia = Issuer(cik="0001045810", name="NVIDIA CORP", name_as_of=date(2026, 1, 1))
        session.add(nvidia)
        session.flush()
        session.add(Security(ticker="NVDA", issuer_id=nvidia.id, ticker_source="test"))
        session.add(Security(ticker="QQQ", ticker_source="test"))
        session.add_all(
            [
                CongressAssetMap(
                    asset_key=QQQ, status="unresolved", asset_text="Invesco QQQ", rows=4,
                    asset_class="other",
                ),
                CongressAssetMap(
                    asset_key="T:GE", status="mapped", method="stated_ticker", confidence="low",
                    ticker="GE", asset_text="GE Aerospace (GE)", stated_ticker="GE", rows=9,
                    asset_class="stock",
                ),
                CongressAssetMap(
                    asset_key="T:NVDA", status="mapped", method="stated_ticker",
                    confidence="high", ticker="NVDA", asset_text="NVIDIA (NVDA)", rows=20,
                    stated_ticker="NVDA", asset_class="stock",
                ),
                CongressAssetMap(
                    asset_key=FUND, status="unresolved", asset_text="Smash Capital Fund II LP",
                    rows=1, asset_class="stock",
                ),
            ]
        )  # fmt: skip
        session.commit()
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    return TestClient(create_app(settings, engine=clean_db))


def keys(page: dict) -> list[str]:
    return [item["asset_key"] for item in page["items"]]


def test_review_lists_the_doubtful_most_reported_first(client: TestClient) -> None:
    page = client.get("/api/congress/assets").json()
    assert (keys(page), page["total"]) == (["T:GE", QQQ, FUND], 3)
    every = client.get("/api/congress/assets", params={"view": "all"}).json()
    assert keys(every)[0] == "T:NVDA"
    assert keys(client.get("/api/congress/assets", params={"q": "invesco"}).json()) == [QQQ]
    one = client.get(f"/api/congress/assets/{quote(QQQ)}").json()
    assert (one["status"], one["rows"], one["override"]) == ("unresolved", 4, None)
    assert client.get("/api/congress/assets/T:NOPE").status_code == 404


def test_overrides(client: TestClient) -> None:
    url = f"/api/congress/assets/{quote(QQQ)}/override"
    mapped = client.put(url, json={"ticker": "qqq", "note": "the ETF"})
    assert mapped.status_code == 200, mapped.text
    body = mapped.json()
    assert (body["status"], body["method"], body["ticker"], body["linked"]) == (
        "mapped",
        "override",
        "QQQ",
        True,  # a security of no company: a fund
    )
    assert body["override"]["note"] == "the ETF"
    assert QQQ not in keys(client.get("/api/congress/assets").json())
    assert keys(client.get("/api/congress/assets", params={"view": "overrides"}).json()) == [QQQ]

    fund = client.put(
        f"/api/congress/assets/{quote(FUND)}/override", json={"no_security": True}
    ).json()
    assert (fund["status"], fund["ticker"]) == ("not_security", None)

    # Removing it resolves the asset again from its name: nothing to go on.
    again = client.delete(url).json()
    assert (again["status"], again["override"], again["linked"]) == ("unresolved", None, False)
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize(
    "body", [{}, {"ticker": "NOT A TICKER"}, {"ticker": "QQQ", "no_security": True}]
)
def test_bad_overrides(client: TestClient, body: dict) -> None:
    url = f"/api/congress/assets/{quote(QQQ)}/override"
    assert client.put(url, json=body).status_code == 422
