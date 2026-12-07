"""A company's institutional ownership (UI-2) and funds in search (UI-1), on the synthetic
quarters of ``test_form13f_derive``."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import Issuer
from tests.integration.test_form13f_derive import (
    ALPHA,
    AMZN,
    BRAVO,
    CHARLIE,
    DELTA,
    ECHO,
    FOXTROT,
    loaded,  # noqa: F401  (fixture)
    rebuild,
)
from tests.support import VALID_UA

pytestmark = pytest.mark.db


@pytest.fixture
def client(loaded: Engine, tmp_path: Path) -> TestClient:  # noqa: F811
    rebuild(loaded)
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    return TestClient(create_app(settings, engine=loaded))


def _cik(engine: Engine, name: str) -> str:
    with Session(engine) as session:
        return session.scalars(select(Issuer.cik).where(Issuer.name == name)).one()


def test_ownership_by_quarter(client: TestClient, loaded: Engine) -> None:  # noqa: F811
    aapl = _cik(loaded, "AAPL INC")
    found = client.get(f"/api/issuers/{aapl}/ownership").json()
    rows = found["quarters"]
    assert [(r["quarter"], r["position_key"], r["holders"]) for r in rows] == [
        ("2025-12-31", "T:AAPL", 4),
        ("2026-03-31", "T:AAPL", 5),
    ]
    latest = rows[-1]
    # CHARLIE hasn't filed the quarter yet: it isn't counted as a seller.
    assert (latest["prev_holders"], latest["first_report"], latest["sold_out"]) == (3, 2, 0)
    assert latest["value"] == 1500 + 1000 + 1000 + 200 + 10000  # FOXTROT's units corrected
    assert found["managers"] == {"2025-12-31": 4, "2026-03-31": 5}

    # One company under two CUSIPs is one security.
    meta = client.get(f"/api/issuers/{_cik(loaded, 'META INC')}/ownership").json()
    assert [(r["position_key"], r["unchanged"]) for r in meta["quarters"]][-1] == ("T:META", 1)
    calls = client.get(
        f"/api/issuers/{_cik(loaded, 'MSFT INC')}/ownership", params={"kind": "CALL"}
    )
    assert [r["new_holders"] for r in calls.json()["quarters"]] == [1]

    assert client.get("/api/issuers/0000999999/ownership").status_code == 404
    assert client.get(f"/api/issuers/{aapl}/ownership", params={"kind": "long"}).status_code == 422


def test_holders(client: TestClient, loaded: Engine) -> None:  # noqa: F811
    aapl = _cik(loaded, "AAPL INC")
    url = f"/api/issuers/{aapl}/holders"
    page = client.get(url, params={"key": "T:AAPL", "quarter": "2026-03-31"}).json()
    assert (page["quarter"], page["previous"], page["total"]) == ("2026-03-31", "2025-12-31", 5)
    assert [h["manager"]["cik"] for h in page["items"]] == [
        FOXTROT[0],
        ALPHA[0],
        DELTA[0],
        ECHO[0],
        BRAVO[0],
    ]
    alpha = page["items"][1]
    assert (alpha["change"], alpha["change_shares"], alpha["change_pct"]) == ("added", 50, 0.5)
    assert alpha["weight"] == pytest.approx(1500 / 12450)
    assert alpha["manager"]["name"] == ALPHA[1]

    added = client.get(
        url, params={"key": "T:AAPL", "quarter": "2026-02-01", "change": "first_report"}
    ).json()
    assert sorted(h["manager"]["cik"] for h in added["items"]) == [BRAVO[0], FOXTROT[0]]
    by_name = client.get(
        url, params={"key": "T:AAPL", "quarter": "2026-03-31", "sort": "name", "order": "asc"}
    ).json()
    assert by_name["items"][0]["manager"]["name"] == ALPHA[1]
    search = client.get(url, params={"key": "T:AAPL", "quarter": "2026-03-31", "q": "echo"})
    assert [h["manager"]["cik"] for h in search.json()["items"]] == [ECHO[0]]
    past = client.get(
        url, params={"key": "T:AAPL", "quarter": "2026-03-31", "offset": 10, "limit": 2}
    ).json()
    assert (past["total"], past["items"]) == (5, [])
    older = client.get(url, params={"key": "T:AAPL", "quarter": "2025-12-31"}).json()
    assert CHARLIE[0] in {h["manager"]["cik"] for h in older["items"]}

    # Another company's CUSIP isn't this one's.
    assert client.get(url, params={"key": f"C:{AMZN}", "quarter": "2026-03-31"}).status_code == 404
    assert client.get(url, params={"key": "T:AAPL"}).status_code == 422  # quarter required

    response = client.get(f"{url}.csv", params={"key": "T:AAPL", "quarter": "2026-03-31"})
    assert response.status_code == 200
    assert "carney-holders-T-AAPL-SH-2026-03-31.csv" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [(r["manager_cik"], r["value_usd"]) for r in rows][:2] == [
        (FOXTROT[0], "10000.0"),
        (ALPHA[0], "1500.0"),
    ]


def test_search_finds_funds(client: TestClient) -> None:
    found = client.get("/api/search", params={"q": "alpha"}).json()
    assert [
        (m["cik"], m["quarter"], m["long_value"], m["positions"]) for m in found["managers"]
    ] == [(ALPHA[0], "2026-03-31", 12450, 6)]
    assert found["filers"] == []  # not an insider
    charlie = client.get("/api/search", params={"q": str(int(CHARLIE[0]))}).json()
    assert [(m["match"], m["quarter"]) for m in charlie["managers"]] == [("cik", "2025-12-31")]
    # Larger managers first among equally good name matches (none starts with "o").
    names = client.get("/api/search", params={"q": "o"}).json()["managers"]
    values = [m["long_value"] for m in names]
    assert len(values) == 4
    assert values == sorted(values, reverse=True)
