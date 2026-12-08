"""Reviewing and overriding what reported assets are, through the API (ID-4)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import CongressAssetMap, CongressTxn, Issuer, Security
from carney.db.models.congress import HOUSE, PARSED, UNPARSED
from carney.sources.congress.loader import load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report, TxnRow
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


# --- documents and rows entered by hand --------------------------------------------------------


def _report(doc_id: str, status: str, rows: list[TxnRow]) -> Report:
    return Report(
        source=HOUSE,
        doc_id=doc_id,
        dataset="house-fd",
        filed_date=date(2026, 3, 31),
        url=f"https://house.test/{doc_id}.pdf",
        kind="electronic" if status == PARSED else "paper",
        chamber=HOUSE,
        filer_last="Alford",
        filer_first="Mark",
        filer_name="Hon. Mark Alford",
        state_dst="MO04",
        parse_status=status,
        unparsed_reason=None if status == PARSED else "scanned paper report",
        pages=None if status == PARSED else 2,
        rows=rows,
    )


def _row(no: int, ticker: str, low: int) -> TxnRow:
    return TxnRow(
        row_no=no,
        clerk_id=None,
        owner="self",
        asset_text=f"{ticker} Inc. ({ticker})",
        stated_ticker=ticker,
        asset_type="ST",
        asset_class="stock",
        txn_type="purchase",
        txn_date=date(2026, 3, 16),
        notification_date=None,
        amount_low=low,
        amount_high=low * 15 - 15,
        amount_text="",
        filing_status="new",
    )


@pytest.fixture
def reports(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        index = MemberIndex.load(session)
        for report in (
            _report("20000001", PARSED, [_row(1, "NVDA", 1_001), _row(2, "AAPL", 15_001)]),
            _report("9000001", UNPARSED, []),
        ):
            load_report(session, report, index=index, parser_version="test", late_days=45)
        session.commit()


ROW = {
    "owner": "spouse",
    "asset_text": "Microsoft Corporation (MSFT)",
    "ticker": "MSFT",
    "asset_class": "stock",
    "txn_type": "sale",
    "txn_date": "2026-01-02",
    "amount": "$50,001 - $100,000",
}


def test_documents_to_enter(client: TestClient, reports) -> None:
    page = client.get("/api/congress/documents").json()
    assert [(d["doc_id"], d["parse_status"], d["pages"]) for d in page["items"]] == [
        ("9000001", "unparsed", 2)
    ]
    assert page["items"][0]["politician"]["name"] == "Mark Alford"
    every = client.get("/api/congress/documents", params={"view": "all"}).json()
    assert every["total"] == 2
    found = client.get("/api/congress/documents", params={"view": "all", "q": "alford"}).json()
    assert found["total"] == 2

    # Entering a scan's rows takes it off the list (CG-4, CG-6).
    added = client.post("/api/congress/documents/house/9000001/rows", json=ROW)
    assert added.status_code == 201, added.text
    (row,) = added.json()["rows"]
    assert (row["method"], row["row_no"], row["amount_low"], row["amount_high"]) == (
        "manual",
        1,
        50_001,
        100_000,
    )
    # Traded 2026-01-02, filed 2026-03-31: 88 days, late (CG-8).
    assert (row["lag_days"], row["late"], row["asset_key"], row["current"]) == (
        88,
        True,
        "T:MSFT",
        True,
    )
    assert client.get("/api/congress/documents").json()["total"] == 0


def test_correcting_and_hiding_parsed_rows(client: TestClient, reports, clean_db: Engine) -> None:
    detail = client.get("/api/congress/documents/house/20000001").json()
    assert [(r["row_no"], r["method"], r["current"]) for r in detail["rows"]] == [
        (1, "text", True),
        (2, "text", True),
    ]
    fixed = client.post(
        "/api/congress/documents/house/20000001/rows",
        json={**ROW, "ticker": "AAPL", "asset_text": "Apple Inc. (AAPL)", "corrects_row_no": 2},
    ).json()
    assert [(r["row_no"], r["method"], r["current"]) for r in fixed["rows"]] == [
        (1, "text", True),
        (2, "text", False),  # stood in for by the manual row
        (1, "manual", True),
    ]
    manual_id = fixed["rows"][2]["id"]
    edited = client.put(
        f"/api/congress/documents/house/20000001/rows/{manual_id}",
        json={**ROW, "amount": "Over $50,000,000", "corrects_row_no": 2},
    ).json()
    assert (edited["rows"][2]["amount_low"], edited["rows"][2]["amount_high"]) == (
        50_000_001,
        None,
    )
    hidden = client.put(
        f"/api/congress/documents/house/20000001/rows/{detail['rows'][0]['id']}/hidden",
        json={"hidden": True},
    ).json()
    assert [r["current"] for r in hidden["rows"]] == [False, False, True]
    # Parsed rows can't be deleted or edited, only hidden or corrected.
    parsed_id = detail["rows"][0]["id"]
    assert (
        client.delete(f"/api/congress/documents/house/20000001/rows/{parsed_id}").status_code == 422
    )
    deleted = client.delete(f"/api/congress/documents/house/20000001/rows/{manual_id}").json()
    assert [r["current"] for r in deleted["rows"]] == [False, True]
    with Session(clean_db) as session:
        assert (
            session.scalars(select(CongressTxn).where(CongressTxn.method == "manual")).all() == []
        )
        # The manual row's asset was mapped when entered, and dropped with its only row.
        assert session.get(CongressAssetMap, "T:MSFT") is None
        assert session.get(CongressAssetMap, "T:AAPL").rows == 1


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"amount": "lots"}, "amount"),
        ({"ticker": "NOT A TICKER"}, "ticker"),
        ({"corrects_row_no": 7}, "corrects_row_no"),
        ({"owner": "cousin"}, "owner"),
    ],
)
def test_bad_rows(client: TestClient, reports, change: dict, field: str) -> None:
    response = client.post("/api/congress/documents/house/20000001/rows", json={**ROW, **change})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][-1] == field


def test_unknown_documents(client: TestClient, reports) -> None:
    assert client.get("/api/congress/documents/house/123").status_code == 404
    assert client.get("/api/congress/documents/senate/20000001").status_code == 404
    assert client.get("/api/congress/documents/other/20000001").status_code == 422
