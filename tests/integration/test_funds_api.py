"""The fund page's API (UI-4) on the synthetic quarters of ``test_form13f_derive``."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import Issuer
from tests.integration.test_form13f_derive import (
    AAPL,
    ALPHA,
    AMZN,
    CHARLIE,
    FOXTROT,
    WMT,
    loaded,  # noqa: F401  (fixture)
    rebuild,
)
from tests.support import VALID_UA

pytestmark = pytest.mark.db

ALPHA_CIK = ALPHA[0]


@pytest.fixture
def client(loaded: Engine, tmp_path: Path) -> TestClient:  # noqa: F811
    rebuild(loaded)
    with Session(loaded) as session:
        session.execute(update(Issuer).where(Issuer.name == "AAPL INC").values(sic="3571"))
        session.execute(update(Issuer).where(Issuer.name == "MSFT INC").values(sic="7372"))
        session.commit()
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    return TestClient(create_app(settings, engine=loaded))


def test_manager_detail(client: TestClient) -> None:
    detail = client.get(f"/api/managers/{int(ALPHA_CIK)}").json()  # leading zeros optional
    assert (detail["cik"], detail["name"]) == (ALPHA_CIK, "ALPHA CAPITAL")
    assert [q["quarter"] for q in detail["quarters"]] == ["2026-03-31", "2025-12-31"]
    latest = detail["quarters"][0]
    assert (latest["long_value"], latest["positions"], latest["new_positions"]) == (12450, 6, 1)
    assert detail["rebuild_pending"] is False
    assert detail["has_insider_filings"] is False
    assert detail["notice"] is None
    assert "CIK=0000900001" in detail["sec_url"]

    assert client.get("/api/managers/0000999999").status_code == 404
    assert client.get("/api/managers/notacik").status_code == 404
    # Hasn't filed the latest quarter: only the older one.
    charlie = client.get(f"/api/managers/{CHARLIE[0]}").json()
    assert [q["quarter"] for q in charlie["quarters"]] == ["2025-12-31"]

    # The insider API says where its page is.
    filer = client.get(f"/api/filers/{ALPHA_CIK}").json()
    assert (filer["is_manager"], filer["has_insider_filings"]) == (True, False)


def test_holdings_paging_sorting_and_filters(client: TestClient) -> None:
    url = f"/api/managers/{ALPHA_CIK}/holdings"
    assert client.get(url).json()["total"] == 8  # every kind by default
    page = client.get(url, params={"kind": "long"}).json()
    assert (page["quarter"], page["previous"]) == ("2026-03-31", "2025-12-31")
    # Sold-out positions included; largest first.
    assert page["total"] == 7
    assert [h["ticker"] for h in page["items"][:3]] == ["NVDA", "AAPL", "MSFT"]
    nvda = page["items"][0]
    assert (nvda["change"], nvda["split_factor"], nvda["prev_shares"]) == ("unchanged", 2.0, 200)
    assert nvda["weight"] == pytest.approx(10000 / 12450)
    aapl = page["items"][1]
    assert (aapl["change"], aapl["change_shares"], aapl["change_pct"]) == ("added", 50, 0.5)
    assert aapl["issuer_cik"] is not None
    assert [f["form_type"] for f in page["filings"]] == ["13F-HR"]

    second = client.get(url, params={"kind": "long", "limit": 2, "offset": 2}).json()
    assert second["total"] == 7
    assert [h["ticker"] for h in second["items"]] == ["MSFT", "META"]
    past_end = client.get(url, params={"kind": "long", "limit": 2, "offset": 50}).json()
    assert (past_end["total"], past_end["items"]) == (7, [])

    by_name = client.get(url, params={"sort": "name", "order": "asc"}).json()
    names = [h["name"] for h in by_name["items"]]
    assert names == sorted(names, key=str.lower)

    sold = client.get(url, params={"kind": "long", "change": ["sold_out", "new"]}).json()
    assert sorted(h["cusip"] for h in sold["items"]) == [AMZN, WMT]
    options = client.get(url, params={"kind": "options"}).json()
    assert [(h["kind"], h["change"], h["weight"]) for h in options["items"]] == [
        ("CALL", "new", None)
    ]
    search = client.get(url, params={"q": "aapl"}).json()
    assert [h["cusip"] for h in search["items"]] == [AAPL]
    older = client.get(url, params={"quarter": "2025-11-02"}).json()
    assert older["quarter"] == "2025-12-31"
    assert {h["change"] for h in older["items"]} == {"first_report"}

    assert client.get(url, params={"change": "bogus"}).status_code == 422
    assert client.get(url, params={"sort": "bogus"}).status_code == 422


def test_holdings_csv(client: TestClient) -> None:
    response = client.get(f"/api/managers/{ALPHA_CIK}/holdings.csv", params={"kind": "long"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "carney-fund-0000900001-2026-03-31.csv" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 7
    assert rows[0]["ticker"] == "NVDA"
    assert rows[0]["value_usd"] == "10000.0"


def test_units_corrected_on_the_page(client: TestClient) -> None:
    page = client.get(f"/api/managers/{FOXTROT[0]}/holdings").json()
    assert sum(h["value"] for h in page["items"]) == 16000
    assert [f["unit_fix"] for f in page["filings"]] == [1000]
    assert "units" in page["filings"][0]["flags"]
    detail = client.get(f"/api/managers/{FOXTROT[0]}").json()
    assert detail["quarters"][0]["flags"] == ["units"]


def test_position_history_and_sectors(client: TestClient) -> None:
    history = client.get(f"/api/managers/{ALPHA_CIK}/positions", params={"key": "T:META"}).json()
    # Two CUSIPs, one position.
    assert [(p["quarter"], p["shares"]) for p in history] == [
        ("2025-12-31", 30),
        ("2026-03-31", 30),
    ]
    sectors = client.get(f"/api/managers/{ALPHA_CIK}/sectors").json()
    assert [s["name"] for s in sectors] == [
        "Industrial Machinery and Computer Equipment",
        "Business Services and Software",
        "Unclassified",
    ]
    assert sectors[0]["value"] == 1500
    assert sum(s["weight"] for s in sectors) == pytest.approx(1.0)
    assert sum(s["value"] for s in sectors) == 12450
