"""Member pages through the API (UI-5): the member, their trades, reporting lag (CG-8), implied
holdings, returns after trades, member search (UI-1), and linking an unmatched filer."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import (
    CongressAssetMap,
    CongressDocument,
    Issuer,
    Politician,
    PoliticianCommittee,
    PoliticianTerm,
)
from carney.db.models.congress import HOUSE, PARSED, UNPARSED
from carney.queries.members import net_range
from carney.sources.congress.loader import load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report, TxnRow
from carney.sources.congress.names import person_key
from tests.backtest_support import add_priced, weekdays

pytestmark = pytest.mark.db

ALFORD = "A000379"
NVIDIA_CIK = "0001045810"
DAYS = weekdays(date(2025, 2, 24), 140)


def _row(
    no: int,
    *,
    ticker: str | None,
    text: str,
    kind: str,
    traded: date,
    low: int,
    high: int | None,
    asset_class: str = "stock",
) -> TxnRow:
    return TxnRow(
        row_no=no,
        clerk_id=None,
        owner="self",
        asset_text=text,
        stated_ticker=ticker,
        asset_type="ST" if ticker else "GS",
        asset_class=asset_class,
        txn_type=kind,
        txn_date=traded,
        notification_date=None,
        amount_low=low,
        amount_high=high,
        amount_text="",
        filing_status="new",
    )


def _report(
    doc_id: str,
    filed: date,
    rows: list[TxnRow],
    *,
    status: str = PARSED,
    last: str = "Alford",
    first: str = "Mark",
    seat: str = "MO04",
) -> Report:
    return Report(
        source=HOUSE,
        doc_id=doc_id,
        dataset="house-fd",
        filed_date=filed,
        url=f"https://house.test/{doc_id}.pdf",
        kind="electronic" if status == PARSED else "paper",
        chamber=HOUSE,
        filer_last=last,
        filer_first=first,
        filer_name=f"Hon. {first} {last}",
        state_dst=seat,
        parse_status=status,
        unparsed_reason=None if status == PARSED else "scanned paper report",
        pages=None if status == PARSED else 3,
        rows=rows,
    )


NVDA_BUY = _row(
    1,
    ticker="NVDA",
    text="NVIDIA Corporation (NVDA)",
    kind="purchase",
    traded=date(2025, 3, 3),
    low=1_001,
    high=15_000,
)
MUNI = _row(
    2,
    ticker=None,
    text="Springfield MO Water Rev Bonds",
    kind="purchase",
    traded=date(2025, 3, 3),
    low=15_001,
    high=50_000,
    asset_class="government",
)
NVDA_TRIM = _row(
    1,
    ticker="NVDA",
    text="NVIDIA Corporation (NVDA)",
    kind="partial_sale",
    traded=date(2025, 3, 10),
    low=1_001,
    high=15_000,
)
XOM_SALE = _row(
    2,
    ticker="XOM",
    text="Exxon Mobil Corporation (XOM)",
    kind="sale",
    traded=date(2025, 4, 1),
    low=1_001,
    high=15_000,
)


def _load(session: Session, *reports: Report) -> None:
    index = MemberIndex.load(session)
    for report in reports:
        load_report(session, report, index=index, parser_version="test", late_days=45)


@pytest.fixture
def loaded(clean_db: Engine) -> Engine:
    with Session(clean_db) as session:
        alford = Politician(
            bioguide_id=ALFORD,
            first_name="Mark",
            last_name="Alford",
            full_name="Mark Alford",
            last_name_key=person_key("Alford"),
            chamber=HOUSE,
            state="MO",
            district=4,
            party="Republican",
            current=True,
        )
        session.add(alford)
        session.flush()
        session.add(
            PoliticianTerm(
                politician_id=alford.id,
                chamber=HOUSE,
                state="MO",
                district=4,
                party="Republican",
                start=date(2023, 1, 3),
                end=date(2027, 1, 3),
            )
        )
        session.add(
            PoliticianCommittee(
                politician_id=alford.id,
                committee_code="HSAG",
                committee_name="House Committee on Agriculture",
                chamber=HOUSE,
                title=None,
                rank=3,
                as_of=date(2026, 12, 1),
            )
        )
        session.flush()
        _load(
            session,
            _report("20000001", date(2025, 3, 14), [NVDA_BUY, MUNI]),
            _report("20000002", date(2025, 4, 30), [NVDA_TRIM, XOM_SALE]),
            _report("9000001", date(2025, 5, 2), [], status=UNPARSED),
            # A filer who matches no member.
            _report(
                "20000009",
                date(2025, 6, 2),
                [NVDA_BUY],
                last="Nobody",
                first="Jane",
                seat="ZZ01",
            ),
        )
        nvidia = Issuer(
            cik=NVIDIA_CIK, name="NVIDIA Corp", name_as_of=date(2025, 1, 1), ticker="NVDA"
        )
        session.add(nvidia)
        session.flush()
        nvda = add_priced(
            session,
            "NVDA",
            DAYS,
            [(100.0 + i, 100.0 + i) for i in range(len(DAYS))],
            issuer_id=nvidia.id,
        )
        add_priced(session, "SPY", DAYS, [(100.0, 100.0)] * len(DAYS))
        session.add(
            CongressAssetMap(
                asset_key="T:NVDA",
                status="mapped",
                method="stated_ticker",
                confidence="high",
                ticker="NVDA",
                security_id=nvda,
                issuer_id=nvidia.id,
                asset_text="NVIDIA Corporation (NVDA)",
                stated_ticker="NVDA",
                asset_class="stock",
                rows=3,
            )
        )
        session.commit()
    return clean_db


@pytest.fixture
def client(loaded: Engine, settings: Settings) -> TestClient:
    settings.prices.benchmarks = ["SPY"]
    return TestClient(create_app(settings, engine=loaded))


def _stranger(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(Politician.id).where(Politician.last_name == "Nobody"))


def test_the_member(client: TestClient) -> None:
    body = client.get(f"/api/members/{ALFORD}").json()
    assert body["politician"]["name"] == "Mark Alford"
    assert (body["reports"], body["transactions"], body["latest_filed"]) == (3, 4, "2025-05-02")
    assert [t["start"] for t in body["terms"]] == ["2023-01-03"]
    assert [c["name"] for c in body["committees"]] == ["House Committee on Agriculture"]
    assert [d["doc_id"] for d in body["unparsed"]] == ["9000001"]
    # Lags 11, 11, 51 (late) and 29 days.
    lag = body["lag"]
    assert (lag["count"], lag["median"], lag["mean"], lag["late"]) == (4, 20.0, 25.5, 1)
    assert lag["p90"] == pytest.approx(44.4)
    assert {b["label"]: b["rows"] for b in lag["buckets"]} == {
        "0–15": 2,
        "16–30": 1,
        "31–45": 0,
        "46–60": 1,
        "61–90": 0,
        "91+": 0,
    }
    # The same member by carney's id.
    by_id = client.get(f"/api/members/{body['politician']['id']}").json()
    assert by_id["politician"]["bioguide_id"] == ALFORD


def test_unknown_members(client: TestClient) -> None:
    assert client.get("/api/members/Z999999").status_code == 404
    assert client.get("/api/members/123456").status_code == 404
    assert client.get("/api/members/not-an-id").status_code == 422


def test_trades_filters_and_csv(client: TestClient) -> None:
    url = f"/api/members/{ALFORD}/trades"
    page = client.get(url).json()
    assert page["total"] == 4
    assert [t["txn_date"] for t in page["items"]] == [
        "2025-04-01",
        "2025-03-10",
        "2025-03-03",
        "2025-03-03",
    ]
    first = page["items"][0]
    assert (first["source"], first["doc_id"], first["filed_date"]) == (
        "house",
        "20000002",
        "2025-04-30",
    )
    sales = client.get(url, params={"txn_type": "sale"}).json()
    assert sorted(t["txn_type"] for t in sales["items"]) == ["partial_sale", "sale"]
    late = client.get(url, params={"late": True}).json()
    assert [(t["asset_text"], t["lag_days"]) for t in late["items"]] == [
        ("NVIDIA Corporation (NVDA)", 51)
    ]
    gov = client.get(url, params={"asset_class": "government"}).json()
    assert gov["total"] == 1
    biggest = client.get(url, params={"sort": "amount", "limit": 1}).json()
    assert biggest["items"][0]["amount_high"] == 50_000
    assert client.get(url, params={"owner": "spouse"}).json()["total"] == 0

    response = client.get(f"{url}.csv", params={"txn_type": "purchase"})
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 2
    assert {r["ticker"] for r in rows} == {"NVDA", ""}
    assert {r["amount_high"] for r in rows} == {"15000", "50000"}


def test_implied_holdings(client: TestClient) -> None:
    body = client.get(f"/api/members/{ALFORD}/holdings").json()
    held = [(h["asset_text"], h["low"], h["high"]) for h in body["items"]]
    # NVDA: bought $1,001-$15,000, then a partial sale of $1,001-$15,000. XOM was sold
    # without a purchase on record: left out.
    assert held == [
        ("Springfield MO Water Rev Bonds", 15_001, 50_000),
        ("NVIDIA Corporation (NVDA)", 0, 13_999),
    ]
    assert body["closed"] == 0


@pytest.mark.parametrize(
    ("trades", "expected"),
    [
        ([("purchase", 1_001, 15_000)], (1_001, 15_000)),
        ([("purchase", 1_001, 15_000), ("purchase", 50_001, None)], (51_002, None)),
        ([("purchase", 15_001, 50_000), ("partial_sale", 1_001, 15_000)], (1, 48_999)),
        ([("purchase", 15_001, 50_000), ("sale", 15_001, 50_000)], (0, 0)),
        ([("purchase", 1_001, 15_000), ("partial_sale", 1_000_001, None)], (0, 0)),
        ([("purchase", 1_001, 15_000), ("exchange", 1_001, 15_000)], (1_001, 15_000)),
    ],
)
def test_net_range(trades, expected) -> None:
    assert net_range(trades) == expected


def _ret(entry: date, days: int) -> float:
    """NVDA rises a dollar a day from 100, opening at the close."""
    i = DAYS.index(entry)
    return (100.0 + i + days - 1) / (100.0 + i) - 1


def test_returns_from_the_filing_and_the_trade_date(client: TestClient) -> None:
    body = client.get(f"/api/members/{ALFORD}/returns").json()
    assert body["benchmark"] == "SPY"
    events = [(e["ticker"], e["side"], e["doc_id"]) for e in body["events"]]
    assert events == [("NVDA", "sell", "20000002"), ("NVDA", "buy", "20000001")]
    buy = body["events"][1]
    # Filed on a Friday: the next open is Monday's. The trade date's open is not achievable.
    assert buy["filed"]["entry_date"] == "2025-03-17"
    assert buy["traded"]["entry_date"] == "2025-03-03"
    filed5 = buy["filed"]["returns"][0]
    traded5 = buy["traded"]["returns"][0]
    assert filed5["ret"] == pytest.approx(_ret(date(2025, 3, 17), 5), abs=1e-6)
    assert traded5["ret"] == pytest.approx(_ret(date(2025, 3, 3), 5), abs=1e-6)
    assert filed5["excess"] == pytest.approx(filed5["ret"], abs=1e-6)  # SPY is flat
    assert (buy["amount_low"], buy["amount_high"]) == (1_001, 15_000)

    summary = {(s["side"], s["days"]): s for s in body["summary"]}
    five = summary[("buy", 5)]
    assert (five["filed"]["count"], five["traded"]["count"]) == (1, 1)
    assert five["filed"]["mean"] == pytest.approx(filed5["ret"], abs=1e-6)
    assert five["traded"]["mean"] == pytest.approx(traded5["ret"], abs=1e-6)
    assert (
        client.get(f"/api/members/{ALFORD}/returns", params={"benchmark": "QQQ"}).status_code == 422
    )


def test_search_finds_members(client: TestClient) -> None:
    for q in ("alford", "mark alford", ALFORD.lower(), "MO-4", "mo04"):
        members = client.get("/api/search", params={"q": q}).json()["members"]
        assert [m["bioguide_id"] for m in members][:1] == [ALFORD], q
    hit = client.get("/api/search", params={"q": "alford"}).json()["members"][0]
    assert (hit["reports"], hit["last_filed"], hit["current"]) == (3, "2025-05-02", True)


def test_linking_an_unmatched_filer(client: TestClient, loaded: Engine) -> None:
    stranger = _stranger(loaded)
    filers = client.get("/api/congress/filers").json()
    assert [(f["politician"]["name"], f["reports"]) for f in filers] == [("Jane Nobody", 1)]
    assert client.get(f"/api/members/{stranger}").json()["politician"]["bioguide_id"] is None

    bad = client.post(f"/api/congress/filers/{stranger}/link", json={"member": "Z999999"})
    assert bad.status_code == 422
    linked = client.post(f"/api/congress/filers/{stranger}/link", json={"member": ALFORD})
    assert linked.status_code == 200, linked.text
    assert (linked.json()["member"]["bioguide_id"], linked.json()["moved"]) == (ALFORD, 1)

    assert client.get("/api/congress/filers").json() == []
    assert client.get(f"/api/members/{ALFORD}").json()["transactions"] == 5
    # The old id now leads to the member; linking twice is refused.
    assert client.get(f"/api/members/{stranger}").json()["politician"]["bioguide_id"] == ALFORD
    again = client.post(f"/api/congress/filers/{stranger}/link", json={"member": ALFORD})
    assert again.status_code == 404
    assert client.get("/api/search", params={"q": "nobody"}).json()["members"] == []

    # Their next report goes to the member.
    with Session(loaded) as session:
        later = _report(
            "20000010",
            date(2025, 7, 1),
            [NVDA_BUY],
            last="Nobody",
            first="Jane",
            seat="ZZ01",
        )
        _load(session, later)
        session.commit()
        owner = session.scalar(
            select(Politician.bioguide_id)
            .join(CongressDocument, CongressDocument.politician_id == Politician.id)
            .where(CongressDocument.filer_name == "Hon. Jane Nobody")
            .distinct()
        )
    assert owner == ALFORD


def test_a_member_without_trades(client: TestClient, loaded: Engine) -> None:
    with Session(loaded) as session:
        session.add(
            Politician(
                bioguide_id="B000001",
                first_name="Quiet",
                last_name="Backbencher",
                full_name="Quiet Backbencher",
                last_name_key=person_key("Backbencher"),
                chamber=HOUSE,
                state="KS",
                district=1,
                current=True,
            )
        )
        session.commit()
    body = client.get("/api/members/B000001").json()
    assert (body["reports"], body["transactions"], body["lag"]["median"]) == (0, 0, None)
    assert client.get("/api/members/B000001/trades").json() == {"items": [], "total": 0}
    assert client.get("/api/members/B000001/holdings").json()["items"] == []
    returns = client.get("/api/members/B000001/returns").json()
    assert returns["events"] == []


def test_dates_are_weekdays() -> None:
    # The fixture's filing-day entry assumes 2025-03-14 is a Friday.
    assert date(2025, 3, 14).weekday() == 4
    assert date(2025, 3, 14) + timedelta(days=3) in DAYS


# --- trades by every member (S-35) ------------------------------------------------------------


def test_congress_trades_by_everyone(client: TestClient) -> None:
    page = client.get("/api/congress/trades").json()
    # Alford's four rows and the unmatched filer's one, the latest report first.
    assert page["total"] == 5
    assert [t["doc_id"] for t in page["items"]][:1] == ["20000009"]
    assert page["items"][0]["politician"]["name"] == "Jane Nobody"
    assert {t["politician"]["bioguide_id"] for t in page["items"]} == {ALFORD, None}

    # One member, by Bioguide ID; an unknown one matches nothing.
    assert client.get("/api/congress/trades", params={"member": ALFORD}).json()["total"] == 4
    unknown = client.get("/api/congress/trades", params={"member": "Z999999"}).json()
    assert unknown == {"items": [], "total": 0}

    # One company: the rows in assets mapped to NVIDIA (two buys and a trim).
    nvidia = client.get("/api/congress/trades", params={"issuer": NVIDIA_CIK}).json()
    assert nvidia["total"] == 3
    assert {t["ticker"] for t in nvidia["items"]} == {"NVDA"}
    assert client.get("/api/congress/trades", params={"issuer": "1"}).json()["total"] == 0

    # Filters combine: chamber, type, amount and filing dates.
    def total(**params: object) -> int:
        return client.get("/api/congress/trades", params=params).json()["total"]

    assert total(chamber="house") == 5
    assert total(chamber="senate") == 0
    assert total(txn_type="sale") == 2
    assert total(min_amount=15_001) == 1
    assert total(since="2025-04-01") == 3
    assert total(since="2025-04-01", until="2025-05-31") == 2
    # Alford's XOM sale (51 days) and the unmatched filer's buy (91 days).
    assert total(late=True) == 2
    assert client.get("/api/congress/trades", params={"nope": 1}).status_code == 422


def test_congress_trades_largest_first(client: TestClient) -> None:
    items = client.get("/api/congress/trades", params={"sort": "amount"}).json()["items"]
    # The muni ($15,001 to $50,000) first; then the $1,001 to $15,000 rows.
    assert (items[0]["amount_low"], items[0]["amount_high"]) == (15_001, 50_000)
    assert all(t["amount_high"] == 15_000 for t in items[1:])


def test_congress_trades_csv(client: TestClient) -> None:
    response = client.get("/api/congress/trades.csv", params={"issuer": NVIDIA_CIK})
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 3
    assert {r["member"] for r in rows} == {"Mark Alford", "Jane Nobody"}
    assert {r["issuer_cik"] for r in rows} == {NVIDIA_CIK}


def test_company_chart_marks_congress_trades(client: TestClient) -> None:
    events = client.get(f"/api/issuers/{NVIDIA_CIK}/chart").json()["events"]
    # One per report, member and side, in trade-date order.
    assert [(e["kind"], e["date"], e["side"], e["who"]) for e in events] == [
        ("congress", "2025-03-03", "buy", "Mark Alford"),
        ("congress", "2025-03-03", "buy", "Jane Nobody"),
        ("congress", "2025-03-10", "sell", "Mark Alford"),
    ]
    first = events[0]
    assert (first["public_date"], first["amount_low"], first["amount_high"]) == (
        "2025-03-14",
        1_001,
        15_000,
    )
    assert first["ref"] == ALFORD
    assert first["url"] == "https://house.test/20000001.pdf"
    assert (
        client.get(f"/api/issuers/{NVIDIA_CIK}/chart", params={"trades": False}).json()["events"]
        == []
    )
