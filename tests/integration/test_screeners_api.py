"""The 13F consensus screener's API (AN-3, UI-7) on the synthetic quarters of
``test_form13f_derive``."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from tests.integration.test_form13f_derive import (
    AAPL,
    AMZN,
    DELTA,
    QUARTER,
    WMT,
    loaded,  # noqa: F401  (fixture)
    rebuild,
)
from tests.support import VALID_UA

pytestmark = pytest.mark.db

URL = "/api/screeners/13f"


@pytest.fixture
def client(loaded: Engine, tmp_path: Path) -> TestClient:  # noqa: F811
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    return TestClient(create_app(settings, engine=loaded))


def test_no_quarters_yet(client: TestClient) -> None:
    assert client.get(URL).status_code == 404


def test_views(client: TestClient, loaded: Engine) -> None:  # noqa: F811
    rebuild(loaded)
    held = client.get(URL).json()
    assert (held["quarter"], held["previous"], held["view"], held["kind"]) == (
        "2026-03-31",
        "2025-12-31",
        "held",
        "SH",
    )
    assert held["quarters"] == ["2026-03-31", "2025-12-31"]
    done = held["completeness"]
    assert (done["managers"], done["previous_managers"]) == (5, 4)  # CHARLIE has yet to file
    assert done["deadline"] == "2026-05-15"
    # Most holders first; ties by value. AMZN, sold by its only holder, isn't held.
    assert [r["ticker"] for r in held["items"]] == ["AAPL", "NVDA", "TSLA", "MSFT", "META", None]
    assert held["total"] == 6
    aapl = held["items"][0]
    assert (aapl["holders"], aapl["prev_holders"], aapl["first_report"], aapl["added"]) == (
        5,
        3,
        2,
        1,
    )
    # FOXTROT's thousands are corrected.
    assert aapl["value"] == 1500 + 1000 + 1000 + 200 + 10000
    assert (aapl["bought"], aapl["net"]) == (500, 500)
    assert aapl["issuer_cik"] is not None
    nvda = held["items"][1]
    assert (nvda["split_factor"], nvda["unchanged"], nvda["net"]) == (2.0, 3, 0)

    few = client.get(URL, params={"min_holders": 4}).json()
    assert [r["ticker"] for r in few["items"]] == ["AAPL", "NVDA", "TSLA"]
    page = client.get(URL, params={"limit": 2, "offset": 2}).json()
    assert (page["total"], [r["ticker"] for r in page["items"]]) == (6, ["TSLA", "MSFT"])
    past = client.get(URL, params={"limit": 2, "offset": 40}).json()
    assert (past["total"], past["items"]) == (6, [])

    bought = client.get(URL, params={"view": "bought"}).json()
    assert [(r["ticker"], r["cusip"], r["net"]) for r in bought["items"]] == [
        ("AAPL", bought["items"][0]["cusip"], 500),
        (None, WMT, 50),
    ]
    sold = client.get(URL, params={"view": "sold"}).json()
    assert [(r["cusip"], r["sold_out"], r["net"]) for r in sold["items"]] == [(AMZN, 1, -100)]
    new = client.get(URL, params={"view": "new"}).json()
    assert [(r["cusip"], r["new_holders"]) for r in new["items"]] == [(WMT, 1)]
    calls = client.get(URL, params={"kind": "CALL", "view": "new"}).json()
    assert [(r["ticker"], r["kind"]) for r in calls["items"]] == [("MSFT", "CALL")]

    older = client.get(URL, params={"quarter": "2025-11-02"}).json()
    assert older["quarter"] == "2025-12-31"
    assert older["completeness"]["previous_managers"] == 0
    assert all(r["first_report"] == r["holders"] for r in older["items"])

    assert client.get(URL, params={"view": "bogus"}).status_code == 422
    assert client.get(URL, params={"kind": "long"}).status_code == 422
    assert client.get(URL, params={"min_holders": 0}).status_code == 422


def test_csv(client: TestClient, loaded: Engine) -> None:  # noqa: F811
    rebuild(loaded)
    response = client.get(f"{URL}.csv", params={"view": "bought"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "carney-13f-bought-SH-2026-03-31.csv" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [(r["ticker"], r["net_usd"]) for r in rows] == [("AAPL", "500.0"), ("", "50.0")]


def test_one_bad_filing_cannot_swamp_the_totals(client: TestClient, loaded: Engine) -> None:  # noqa: F811
    # DELTA reports 1 share of AAPL worth $1,000: at that price its "sale" of 99 shares would be
    # $99,000, more than the $1,000 it held. A sale is capped at the position's value.
    with Session(loaded) as session:
        session.execute(
            text(
                "UPDATE holding_13f AS h SET amount = 1 FROM filing_13f AS f, filer AS m "
                "WHERE f.filing_id = h.filing_id AND m.id = f.manager_id AND m.cik = :cik "
                "AND f.quarter = :quarter AND h.cusip = :cusip"
            ),
            {"cik": DELTA[0], "quarter": QUARTER, "cusip": AAPL},
        )
        session.commit()
    rebuild(loaded)
    aapl = client.get(URL).json()["items"][0]
    assert (aapl["ticker"], aapl["reduced"]) == ("AAPL", 1)
    assert (aapl["bought"], aapl["sold"], aapl["net"]) == (500, 1000, -500)
