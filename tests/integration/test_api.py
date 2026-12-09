"""The read API: insider feed and CSV, search, company and insider pages, status and jobs."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.config import Settings
from carney.db.models import (
    CorporateAction,
    CusipMap,
    Filer,
    Filing,
    InsiderTxn,
    Issuer,
    ParseError,
    PriceBar,
    PriceSeries,
    SecIndexEntry,
    Security,
)
from carney.ingest.bookkeeping import put_state, record_failure
from carney.ingest.runs import start_run
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.form13f import loader as form13f_loader
from carney.sources.sec.form13f.xml_parser import parse_13f_submission
from carney.sources.sec.ownership.loader import load_filings
from carney.sources.sec.ownership.xml_parser import parse_ownership_submission
from tests.support import (
    VALID_UA,
    form13f_submission,
    make_filing,
    submission,
    submission_accessions,
    truncate_all,
)

pytestmark = pytest.mark.db

TODAY = datetime.now(EASTERN).date()
WOODWARD = "0000950170-24-127503"
ORIGINAL = "0000000001-26-000003"
AMENDMENT = "0000000001-26-000004"
FLAGGED = "0000000002-26-000005"
KITE_13F = "0000919574-26-005428"


def synthetic() -> list:
    return [
        make_filing("0000000001-26-000001", ticker="OLD", filed=date(2025, 1, 10), codes=("S",)),
        make_filing(
            "0000000001-26-000002",
            filed=TODAY - timedelta(days=5),
            codes=("P",),
            shares="1000",
            price="20",
            director=True,
        ),
        make_filing(
            ORIGINAL,
            owners=("0000000102",),
            owner_name="Roe Richard",
            filed=TODAY - timedelta(days=40),
            codes=("S",),
        ),
        make_filing(
            AMENDMENT,
            form_type="4/A",
            owners=("0000000102",),
            owner_name="Roe Richard",
            filed=TODAY - timedelta(days=30),
            orig=TODAY - timedelta(days=40),
            codes=("S", "S"),
        ),
        make_filing(
            PLANNED,
            owners=("0000000104",),
            owner_name="Poe Paula",
            filed=date(2025, 1, 14),
            codes=("P",),
            aff10b5one=True,
        ),
        make_filing(
            FLAGGED,
            issuer_cik="0000000002",
            issuer_name="+Plus Corp",
            ticker="PLS",
            owners=("0000000103",),
            owner_name="=Evil Name",
            filed=date(2025, 6, 2),
            codes=("P",),
            shares="5000",
            price="5000",
        ),
    ]


def weekdays(start: date, end: date) -> list[date]:
    return [
        start + timedelta(days=i)
        for i in range((end - start).days + 1)
        if (start + timedelta(days=i)).weekday() < 5
    ]


SPLIT = date(2025, 1, 9)
#: Test Co's closes as traded, January 2025, around a 2-for-1 split: 100, 102, 104, then 52, 53, …
CLOSES = {
    d: 100.0 + 2 * i if d < SPLIT else 49.0 + i
    for i, d in enumerate(weekdays(date(2025, 1, 6), date(2025, 1, 31)))
}
#: SPY, the default benchmark, through March.
SPY = {d: 500.0 + i for i, d in enumerate(weekdays(date(2025, 1, 6), date(2025, 3, 31)))}
PLANNED = "0000000001-26-000006"


def add_prices(session: Session) -> None:
    """Test Co has two share classes: TST with prices (and a split), TST-B not fetched yet.
    Opens are half a dollar below the closes."""
    issuer_id = session.scalar(select(Issuer.id).where(Issuer.cik == "0000000001"))
    tst = Security(ticker="TST", issuer_id=issuer_id, ticker_source="company_tickers", listed=True)
    tst_b = Security(
        ticker="TST-B",
        issuer_id=issuer_id,
        ticker_source="company_tickers",
        listed=True,
        is_primary=False,
    )
    spy = Security(ticker="SPY", ticker_source="config", listed=True)
    session.add_all([tst, tst_b, spy])
    session.flush()
    for security, closes in ((tst, CLOSES), (spy, SPY)):
        session.add(
            PriceSeries(
                security_id=security.id,
                status="ok",
                provider="yahoo",
                first_date=min(closes),
                last_date=max(closes),
                bars=len(closes),
                attempted_at=datetime.now(EASTERN),
                succeeded_at=datetime.now(EASTERN),
            )
        )
        session.add_all(
            PriceBar(
                security_id=security.id,
                date=d,
                open=close - 0.5,
                high=close + 1,
                low=close - 1,
                close=close,
                volume=1000,
                adj_close=close / 2 if security is tst and d < SPLIT else close,
                provider="yahoo",
            )
            for d, close in closes.items()
        )
    session.add(
        CorporateAction(security_id=tst.id, date=SPLIT, kind="split", value=2.0, provider="yahoo")
    )


@pytest.fixture(scope="module")
def client(engine: Engine, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    truncate_all(engine)
    with Session(engine) as session:
        load_filings(
            session, [parse_ownership_submission(submission(a)) for a in submission_accessions()]
        )
        load_filings(session, synthetic())
        record_failure(
            session, source="sec-insider", document_key="X-1", stage="fetch", error="gone (404)"
        )
        try:
            raise ValueError("bad XML")
        except ValueError as exc:
            record_failure(
                session, source="sec-insider", document_key="X-2", stage="parse", error=exc
            )
        session.add_all(
            SecIndexEntry(
                accession=f"X-{i}",
                form_type="4",
                filed_date=date(2024, 11, 15),
                cik="0000000001",
                discovered_via="daily-index",
                status=status,
            )
            for i, status in enumerate(["pending", "pending", "failed"])
        )
        add_prices(session)
        form13f_loader.load_filings(session, [parse_13f_submission(form13f_submission(KITE_13F))])
        # A fund manager and a company held by funds, with no insider filings (13F, phase 2).
        session.add(
            Filer(
                cik="0000999001",
                name="Thomas Capital Management LLC",
                name_as_of=date(2025, 1, 1),
                kind="entity",
            )
        )
        session.add(Issuer(cik="0000999002", name="Held Only Corp", name_as_of=date(2025, 1, 1)))
        session.commit()
    settings = Settings(
        _env_file=None,
        database={"url": str(engine.url.render_as_string(hide_password=False))},
        general={"data_dir": tmp_path_factory.mktemp("data")},
        sec={"user_agent": VALID_UA},
    )
    yield TestClient(create_app(settings, engine=engine))
    truncate_all(engine)


def feed(client: TestClient, **params) -> dict:
    response = client.get("/api/insider/transactions", params={"limit": 500, **params})
    assert response.status_code == 200, response.text
    return response.json()


def db_count(engine: Engine, *where) -> int:
    with Session(engine) as session:
        stmt = (
            select(func.count())
            .select_from(InsiderTxn)
            .join(Filing, Filing.id == InsiderTxn.filing_id)
            .where(Filing.superseded_by_id.is_(None), *where)
        )
        return session.scalar(stmt) or 0


# --- feed -------------------------------------------------------------------------------------


def test_feed_lists_current_transactions_newest_first(client: TestClient, engine: Engine) -> None:
    page = feed(client)
    items = page["items"]
    assert page["next_cursor"] is None
    assert len(items) == db_count(engine, InsiderTxn.is_holding.is_(False))
    keys = [(item["public_at"], item["id"]) for item in items]
    assert keys == sorted(keys, reverse=True)
    accessions = {item["filing"]["accession"] for item in items}
    assert AMENDMENT in accessions
    assert ORIGINAL not in accessions  # superseded by the amendment (ING-8)
    assert not any(item["is_holding"] for item in items)
    for item in items:
        assert item["owners"], item
        assert item["filing"]["url"].startswith("https://www.sec.gov/Archives/edgar/data/")
    newest = items[0]
    assert (newest["filing"]["accession"], newest["trade_type"], newest["value"]) == (
        "0000000001-26-000002",
        "open_market_buy",
        20000.0,
    )
    assert newest["owners"][0]["roles"]["is_director"] is True


def test_joint_filings_list_their_rows_once_with_every_owner(client: TestClient) -> None:
    items = [i for i in feed(client)["items"] if i["issuer"]["ticker"] == "ACR"]
    assert len(items) == 3  # three sales, filed jointly by two owners
    for item in items:
        assert [o["name"] for o in item["owners"]] == [
            "Eagle Point Credit Management LLC",
            "Eagle Point DIF GP I LLC",
        ]


@pytest.mark.parametrize(
    ("params", "check"),
    [
        ({"trade_type": ["open_market_buy"]}, lambda i: i["trade_type"] == "open_market_buy"),
        (
            {"trade_type": ["open_market_buy", "open_market_sell"]},
            lambda i: i["trade_type"] in {"open_market_buy", "open_market_sell"},
        ),
        ({"form": ["5"]}, lambda i: i["filing"]["form_type"] in {"5", "5/A"}),
        ({"form": ["4"]}, lambda i: i["filing"]["form_type"] in {"4", "4/A"}),
        ({"role": ["director"]}, lambda i: any(o["roles"]["is_director"] for o in i["owners"])),
        (
            {"role": ["ten_percent_owner"]},
            lambda i: any(o["roles"]["is_ten_percent_owner"] for o in i["owners"]),
        ),
        ({"min_value": 100000}, lambda i: (i["value"] or 0) >= 100000),
        ({"exclude_planned": True}, lambda i: not i["is_10b5_1"]),
        ({"derivative": True}, lambda i: i["is_derivative"]),
        ({"derivative": False}, lambda i: not i["is_derivative"]),
        (
            {"since": "2024-11-15", "until": "2024-11-15"},
            lambda i: i["filing"]["public_date"] == "2024-11-15",
        ),
        ({"since": "2025-01-01"}, lambda i: i["filing"]["public_date"] >= "2025-01-01"),
        ({"until": "2025-01-10"}, lambda i: i["filing"]["public_date"] <= "2025-01-10"),
    ],
)
def test_feed_filters(client: TestClient, params: dict, check) -> None:
    everything = feed(client)["items"]
    items = feed(client, **params)["items"]
    assert items, params
    assert all(check(item) for item in items)
    assert len(items) == sum(1 for item in everything if check(item))


def test_feed_by_company_and_insider(client: TestClient, engine: Engine) -> None:
    with Session(engine) as session:
        woodward = session.scalars(select(Issuer).where(Issuer.cik == "0000108312")).one()
        cromwell = session.scalars(select(Filer).where(Filer.cik == "0001454930")).one()
    items = feed(client, issuer_id=woodward.id)["items"]
    assert {i["issuer"]["name"] for i in items} == {"Woodward, Inc."}
    assert len(items) == 4  # 5 rows, one a holding
    assert len(feed(client, issuer_id=woodward.id, holdings=True)["items"]) == 5
    assert feed(client, filer_id=cromwell.id)["items"] == items


def test_holdings_on_request(client: TestClient) -> None:
    assert feed(client, form=["3"])["items"] == []  # a Form 3 reports holdings only
    holdings = feed(client, form=["3"], holdings=True)["items"]
    assert len(holdings) == 8
    assert all(i["is_holding"] for i in holdings)


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        ("public", "desc"),
        ("public", "asc"),
        ("value", "desc"),
        ("value", "asc"),
        ("txn_date", "desc"),
    ],
)
def test_pages_cover_every_row_once(client: TestClient, sort: str, order: str) -> None:
    everything = [i["id"] for i in feed(client, sort=sort, order=order)["items"]]
    paged: list[int] = []
    cursor = None
    while True:
        page = feed(
            client, sort=sort, order=order, limit=4, **({"cursor": cursor} if cursor else {})
        )
        paged += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert paged == everything
    assert len(set(paged)) == len(paged)


def test_sorting_by_value(client: TestClient, engine: Engine) -> None:
    items = feed(client, sort="value")["items"]
    values = [i["value"] for i in items]
    assert None not in values  # rows without a value are left out
    assert values == sorted(values, reverse=True)
    assert len(items) == db_count(engine, InsiderTxn.value.is_not(None))
    assert values[0] == 1083527.28  # Woodward's 10b5-1 sale


def test_flagged_rows_have_no_value(client: TestClient) -> None:
    [item] = [i for i in feed(client)["items"] if i["filing"]["accession"] == FLAGGED]
    assert item["flags"] == ["price_equals_shares"]
    assert item["value"] is None


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"cursor": "not-a-cursor"}, 400),
        ({"limit": 0}, 422),
        ({"limit": 501}, 422),
        ({"trade_type": ["insider_trading"]}, 422),
        ({"role": ["janitor"]}, 422),
        ({"sorting": "value"}, 422),  # unknown parameters are refused
    ],
)
def test_feed_rejects_bad_parameters(client: TestClient, params: dict, status: int) -> None:
    response = client.get("/api/insider/transactions", params=params)
    assert response.status_code == status, response.text


def test_cursor_belongs_to_its_sort_order(client: TestClient) -> None:
    cursor = feed(client, limit=1)["next_cursor"]
    response = client.get("/api/insider/transactions", params={"cursor": cursor, "sort": "value"})
    assert response.status_code == 400


def test_csv_export(client: TestClient) -> None:
    response = client.get(
        "/api/insider/transactions.csv", params={"trade_type": ["open_market_buy"]}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == len(feed(client, trade_type=["open_market_buy"])["items"])
    by_accession = {row["accession"]: row for row in rows}
    monachil = by_accession["0001953807-24-000001"]
    assert (monachil["ticker"], monachil["value"], monachil["owner_roles"]) == (
        "MONIX",
        "25000.00",
        "Director",
    )
    flagged = by_accession[FLAGGED]
    assert flagged["issuer_name"] == "'+Plus Corp"  # not run as a spreadsheet formula
    assert flagged["owner_names"] == "'=Evil Name"
    assert flagged["flags"] == "price_equals_shares"
    assert flagged["value"] == ""


def test_csv_export_row_limit(client: TestClient) -> None:
    response = client.get("/api/insider/transactions.csv", params={"max_rows": 3})
    assert len(response.text.strip().splitlines()) == 4  # header + 3


# --- search -----------------------------------------------------------------------------------


def search(client: TestClient, q: str) -> dict:
    response = client.get("/api/search", params={"q": q})
    assert response.status_code == 200, response.text
    return response.json()


def test_search_companies(client: TestClient) -> None:
    [hit] = search(client, "woodward")["issuers"]
    assert (hit["name"], hit["ticker"], hit["match"], hit["last_public_date"]) == (
        "Woodward, Inc.",
        "WWD",
        "name",
        "2024-11-15",
    )
    assert search(client, "wwd")["issuers"][0]["match"] == "ticker"
    assert search(client, "108312")["issuers"][0]["name"] == "Woodward, Inc."
    assert search(client, "0000108312")["issuers"][0]["match"] == "cik"
    assert search(client, "OLD")["issuers"][0]["match"] == "former_ticker"
    assert search(client, "xai octagon")["issuers"][0]["ticker"] == "XFLT"


def test_search_insiders_by_name_in_any_order(client: TestClient) -> None:
    [hit] = search(client, "thomas cromwell")["filers"]
    assert hit["name"] == "Cromwell Thomas G"
    assert hit["latest_issuer"]["name"] == "Woodward, Inc."
    assert hit["latest_roles"]["officer_title"] == "EVP and COO"
    names = [h["name"] for h in search(client, "thomas")["filers"]]
    # The fund manager "Thomas Capital Management LLC" files no insider reports.
    assert set(names) == {"Cromwell Thomas G", "Knipper Thomas"}


def test_search_needs_a_query(client: TestClient) -> None:
    assert client.get("/api/search", params={"q": ""}).status_code == 422
    assert search(client, "   ") == {
        "query": "   ",
        "issuers": [],
        "filers": [],
        "managers": [],
        "holders": [],
        "members": [],
    }
    assert search(client, "100%_") == {
        "query": "100%_",
        "issuers": [],
        "filers": [],
        "managers": [],
        "holders": [],
        "members": [],
    }


# --- company and insider pages ----------------------------------------------------------------


def test_company_page(client: TestClient) -> None:
    response = client.get("/api/issuers/108312")
    assert response.status_code == 200
    page = response.json()
    assert (page["cik"], page["name"], page["ticker"], page["sic"]) == (
        "0000108312",
        "Woodward, Inc.",
        "WWD",
        "3620",
    )
    assert "CIK=0000108312" in page["sec_url"]
    assert [t["ticker"] for t in page["tickers"]] == ["WWD"]
    [insider] = page["insiders"]
    assert insider["filer"]["name"] == "Cromwell Thomas G"
    assert insider["roles"]["officer_title"] == "EVP and COO"
    assert (insider["filings"], insider["sells"]["trades"], insider["sells"]["planned"]) == (
        1,
        2,
        2,
    )
    assert insider["sells"]["value"] == pytest.approx(1083527.28 + 302238.40)


def test_company_page_activity(client: TestClient) -> None:
    page = client.get("/api/issuers/1").json()
    assert [t["ticker"] for t in page["tickers"]] == ["TST", "OLD"]
    windows = {w["days"]: w for w in page["activity"]}
    assert set(windows) == {90, 365}
    recent = windows[90]
    assert (recent["buys"]["trades"], recent["buys"]["value"], recent["buyers"]) == (1, 20000.0, 1)
    # The amended filing counts once, as amended: two sales by one insider.
    assert (recent["sells"]["trades"], recent["sells"]["value"], recent["sellers"]) == (
        2,
        2000.0,
        1,
    )
    assert windows[365]["sells"]["trades"] == 2  # the January 2025 sale is older
    people = {i["filer"]["name"]: i for i in page["insiders"]}
    assert people["Roe Richard"]["filings"] == 1  # the original is superseded
    assert people["Doe Jane"]["roles"]["is_director"] is True


def test_insider_page(client: TestClient) -> None:
    page = client.get("/api/filers/0000000101").json()
    assert page["name"] == "Doe Jane"
    assert "CIK=0000000101" in page["sec_url"]
    [company] = page["companies"]
    assert company["issuer"]["ticker"] == "TST"
    assert company["filings"] == 2
    # Roles as of the latest filing (a director), not the earlier one (an officer).
    assert company["roles"]["is_director"] is True
    assert company["roles"]["is_officer"] is False
    assert (company["buys"]["trades"], company["sells"]["trades"]) == (1, 1)
    assert company["last_public_date"] == (TODAY - timedelta(days=5)).isoformat()


def test_joint_filers_each_get_the_company(client: TestClient) -> None:
    for cik in ("1607203", "1836609"):
        [company] = client.get(f"/api/filers/{cik}").json()["companies"]
        assert company["issuer"]["ticker"] == "ACR"
        assert company["sells"]["trades"] == 3


def chart(client: TestClient, cik: str, **params) -> dict:
    response = client.get(f"/api/issuers/{cik}/chart", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_chart_bars_are_split_adjusted(client: TestClient) -> None:
    page = chart(client, "1")
    assert [s["ticker"] for s in page["securities"]] == ["TST", "TST-B"]
    shown = page["security"]
    assert (shown["ticker"], shown["status"], shown["bars"]) == ("TST", "ok", len(CLOSES))
    assert [b["close"] for b in page["bars"][:6]] == [50.0, 51.0, 52.0, 52.0, 53.0, 54.0]
    first = page["bars"][0]
    assert (first["open"], first["high"], first["low"]) == (49.75, 50.5, 49.5)
    assert first["volume"] == 2000
    assert page["splits"] == [{"date": SPLIT.isoformat(), "ratio": 2.0}]
    since = chart(client, "1", since="2025-01-08")
    assert since["bars"][0]["date"] == "2025-01-08"
    assert len(since["bars"]) == len(CLOSES) - 2


def test_chart_trades(client: TestClient) -> None:
    trades = chart(client, "1")["trades"]
    summary = [(t["txn_date"], t["side"], t["trades"], t["value"], t["insiders"]) for t in trades]
    assert summary == [
        ("2025-01-10", "sell", 1, 1000.0, ["Doe Jane"]),
        ("2025-01-14", "buy", 1, 1000.0, ["Poe Paula"]),
        # The amendment's two sales, not the superseded original's one.
        ((TODAY - timedelta(days=30)).isoformat(), "sell", 2, 2000.0, ["Roe Richard"]),
        ((TODAY - timedelta(days=5)).isoformat(), "buy", 1, 20000.0, ["Doe Jane"]),
    ]
    assert chart(client, "1", trades=False)["trades"] == []


def test_chart_of_a_class_without_prices(client: TestClient) -> None:
    page = chart(client, "1", ticker="TST-B")
    assert page["security"]["ticker"] == "TST-B"
    assert page["security"]["status"] is None
    assert (page["bars"], page["splits"]) == ([], [])


def test_chart_of_a_company_without_securities(client: TestClient) -> None:
    page = chart(client, "108312")
    assert (page["securities"], page["security"], page["bars"]) == ([], None, [])
    [day] = page["trades"]
    assert (day["side"], day["trades"], day["planned"]) == ("sell", 2, 2)
    assert day["insiders"] == ["Cromwell Thomas G"]


@pytest.mark.parametrize(
    "path",
    ["/api/issuers/999999/chart", "/api/issuers/1/chart?ticker=WWD"],
)
def test_chart_not_found(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


# --- returns after insider trades ---------------------------------------------------------------


def returns(client: TestClient, cik: str, **params) -> dict:
    response = client.get(f"/api/filers/{cik}/returns", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def summary(page: dict, side: str, days: int) -> dict:
    [found] = [s for s in page["summary"] if (s["side"], s["days"]) == (side, days)]
    return found


def test_returns_after_each_trade(client: TestClient) -> None:
    page = returns(client, "0000000101")
    assert (page["benchmark"], page["benchmarks"]) == ("SPY", ["SPY", "IWM", "QQQ"])
    assert page["horizons"] == [5, 20, 60, 120]
    recent, sale = page["events"]  # latest disclosure first
    assert (recent["side"], recent["status"], recent["ticker"]) == ("buy", "no_prices", "TST")
    assert [r["status"] for r in recent["returns"]] == ["no_prices"] * 4

    assert (sale["side"], sale["public_date"], sale["price"]) == ("sell", "2025-01-10", 10.0)
    # Disclosed on Friday the 10th with no acceptance time: in at Monday's open.
    assert (sale["status"], sale["entry_date"], sale["entry_price"]) == ("ok", "2025-01-13", 53.5)
    five, twenty, *_ = sale["returns"]
    assert (five["status"], five["exit_date"]) == ("ok", "2025-01-17")
    assert five["ret"] == pytest.approx(58 / 53.5 - 1, abs=1e-6)
    assert five["benchmark"] == pytest.approx(509 / 504.5 - 1, abs=1e-6)
    assert five["excess"] == pytest.approx(five["ret"] - five["benchmark"], abs=1e-6)
    assert twenty["status"] == "ended"  # TST's prices stop at the end of January; SPY's go on

    sells = summary(page, "sell", 5)
    assert (sells["ret"]["count"], sells["excess"]["count"]) == (1, 1)
    assert sells["excess"]["mean"] == pytest.approx(five["excess"], abs=1e-6)
    assert summary(page, "sell", 20)["ret"]["count"] == 0


def test_returns_summary_leaves_out_plan_trades(client: TestClient) -> None:
    page = returns(client, "0000000104")
    [buy] = page["events"]
    assert (buy["planned"], buy["entry_date"], buy["returns"][0]["exit_date"]) == (
        1,
        "2025-01-15",
        "2025-01-21",
    )
    assert summary(page, "buy", 5)["ret"]["count"] == 0
    planned = returns(client, "0000000104", include_planned=True)
    assert planned["include_planned"] is True
    assert summary(planned, "buy", 5)["ret"]["mean"] == pytest.approx(60 / 55.5 - 1, abs=1e-6)


def test_returns_against_a_benchmark_without_prices(client: TestClient) -> None:
    page = returns(client, "0000000101", benchmark="qqq")
    assert page["benchmark"] is None
    sale = page["events"][1]
    assert sale["returns"][0]["ret"] is not None
    assert sale["returns"][0]["excess"] is None


@pytest.mark.parametrize(
    ("path", "status"),
    [("/api/filers/42/returns", 404), ("/api/filers/0000000101/returns?benchmark=XYZ", 422)],
)
def test_returns_errors(client: TestClient, path: str, status: int) -> None:
    assert client.get(path).status_code == status


@pytest.mark.parametrize("path", ["/api/issuers/999999", "/api/issuers/abc", "/api/filers/42"])
def test_unknown_entities(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


# --- status -----------------------------------------------------------------------------------


def test_freshness(client: TestClient) -> None:
    source, form13f, schedule13, form144, house, senate, prices = client.get(
        "/api/freshness"
    ).json()
    assert (schedule13["source"], schedule13["latest_public_date"]) == ("sec-13dg", None)
    assert (form144["source"], form144["latest_public_date"]) == ("sec-144", None)
    assert source["source"] == "sec-insider"
    assert (house["source"], house["latest_public_date"]) == ("congress-house", None)
    assert senate["source"] == "congress-senate"
    assert source["latest_public_date"] == (TODAY - timedelta(days=5)).isoformat()
    assert source["running"] is False
    assert (form13f["source"], form13f["latest_public_date"]) == ("sec-13f", "2026-08-14")
    assert (prices["source"], prices["label"]) == ("prices", "Daily prices")


def test_status(client: TestClient, engine: Engine) -> None:
    source, form13f, schedule13, form144, house, senate = client.get("/api/status").json()[
        "sources"
    ]
    assert schedule13["counts"]["filings"] == 0
    assert form144["counts"]["filings"] == 0
    assert form144["notice"].startswith("Form 144 has been filed electronically only since")
    assert (house["counts"]["filings"], house["notice"]) == (0, None)
    # Off unless turned on: the eFD's terms are the operator's to accept.
    assert senate["notice"].startswith("Off in settings (congress.senate)")
    assert source["notice"] is None
    assert source["counts"]["filings"] == 17
    # Only companies and filers with insider filings: not "Held Only Corp" or the fund managers.
    assert source["counts"]["issuers"] == 12
    with Session(engine) as session:
        filers = session.scalar(select(func.count()).select_from(Filer))
    assert source["counts"]["insiders"] == filers - 2
    assert source["errors"] == {"fetch": 1, "parse": 1}
    assert source["queue"] == {"pending": 2, "failed": 1}
    assert source["flags"] == {"price_equals_shares": 1}
    assert source["coverage"]["start_date"] == "2020-01-01"

    assert form13f["label"] == "Institutional holdings (Form 13F)"
    assert form13f["counts"] == {
        "filings": 1,
        "managers": 1,
        "holdings": 16,
        "quarters": 1,
        # Loaded, not yet rebuilt (and the quarter after it, whose changes compare with it).
        "quarters_to_rebuild": 2,
    }
    assert (form13f["errors"], form13f["queue"], form13f["flags"]) == ({}, {}, {})


def test_cusip_status(client: TestClient, engine: Engine) -> None:
    cusips = client.get("/api/status").json()["cusips"]
    assert (cusips["counts"], cusips["coverage"], cusips["openfigi_key"]) == ({}, None, False)
    with Session(engine) as session:
        session.add_all(
            [
                CusipMap(cusip="12769G100", status="mapped", ticker="CZR", confidence="high"),
                CusipMap(cusip="02156K103", status="mapped", ticker="OPTU", confidence="low"),
                CusipMap(cusip="37940XAU6", status="unlisted"),
            ]
        )
        put_state(
            session,
            "cusips",
            "coverage",
            {
                "quarter": "2026-06-30",
                "value": 100,
                "mapped": 96,
                "linked": 90,
                "at": "2026-09-04T03:00:00-04:00",
            },
        )
        session.commit()
    try:
        cusips = client.get("/api/status").json()["cusips"]
        assert cusips["counts"] == {"mapped": 2, "unlisted": 1}
        assert (cusips["low_confidence"], cusips["overrides"]) == (1, 0)
        assert cusips["coverage"]["mapped"] == 96
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM cusip_map"))
            conn.execute(text("DELETE FROM source_state WHERE source = 'cusips'"))


def test_price_status(client: TestClient) -> None:
    prices = client.get("/api/status").json()["prices"]
    assert set(prices["counts"]) == {
        "securities",
        "listed",
        "with_prices",
        "no_data",
        "failing",
        "mismatched",
    }
    assert prices["last_run"] is None


def test_failures(client: TestClient) -> None:
    page = client.get("/api/failures").json()
    assert [f["document_key"] for f in page["items"]] == ["X-2", "X-1"]
    assert page["next_before_id"] is None
    parse = page["items"][0]
    assert (parse["stage"], parse["error_type"], parse["archived"]) == (
        "parse",
        "ValueError",
        False,
    )
    detail = client.get(f"/api/failures/{parse['id']}").json()
    assert "Traceback" in detail["detail"]
    only_fetch = client.get("/api/failures", params={"stage": "fetch"}).json()["items"]
    assert [f["document_key"] for f in only_fetch] == ["X-1"]
    assert client.get("/api/failures", params={"resolved": True}).json()["items"] == []
    assert client.get("/api/failures/999999").status_code == 404


def test_runs_and_cancelling_one(client: TestClient, engine: Engine) -> None:
    for kind in ("a", "b", "c"):
        with start_run(engine, source="test-runs", kind=kind):
            pass
    with start_run(engine, source="test-runs", kind="long") as running:
        first = client.get("/api/runs", params={"source": "test-runs", "limit": 2}).json()
        assert [r["kind"] for r in first["items"]] == ["long", "c"]
        rest = client.get(
            "/api/runs",
            params={"source": "test-runs", "before_id": first["next_before_id"]},
        ).json()
        assert [r["kind"] for r in rest["items"]] == ["b", "a"]
        assert rest["next_before_id"] is None

        assert client.post(f"/api/runs/{running.id}/cancel").status_code == 204
        assert client.get(f"/api/runs/{running.id}").json()["status"] == "cancelling"
        assert client.post(f"/api/runs/{running.id}/cancel").status_code == 409
        with pytest.raises(Exception, match="cancel"):
            running.heartbeat(force=True)
    assert client.get("/api/runs/999999").status_code == 404


def test_queueing_and_cancelling_jobs(client: TestClient, engine: Engine) -> None:
    response = client.post("/api/jobs", json={"job": "insider-latest"})
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]
    assert client.post("/api/jobs", json={"job": "insider-latest"}).status_code == 409

    backfill = client.post(
        "/api/jobs", json={"job": "insider-backfill", "since": "2021-01-01", "force": True}
    ).json()["job_id"]
    retry = client.post("/api/jobs", json={"job": "insider-retry", "failure_ids": [1, 2]})
    assert retry.status_code == 201
    prices = client.post("/api/jobs", json={"job": "prices-update", "tickers": ["brk.b"]})
    assert prices.status_code == 201

    active = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
    assert active[job_id]["task_name"] == "carney.sec.insider_hourly"
    assert active[job_id]["status"] == "todo"
    assert active[job_id]["args"] == {"triggered_by": "ui"}
    assert active[backfill]["args"] == {
        "since": "2021-01-01",
        "until": None,
        "force": True,
        "triggered_by": "ui",
    }
    assert active[retry.json()["job_id"]]["args"]["error_ids"] == [1, 2]
    assert active[prices.json()["job_id"]]["task_name"] == "carney.prices.update"
    assert active[prices.json()["job_id"]]["args"]["tickers"] == ["BRK-B"]
    assert len(client.get("/api/status").json()["jobs"]) == 4

    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 204
    assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409
    jobs = {j["id"]: j for j in client.get("/api/jobs").json()}
    assert jobs[job_id]["status"] == "cancelled"
    # Cancelled, so the same job can be queued again.
    assert client.post("/api/jobs", json={"job": "insider-latest"}).status_code == 201

    assert client.post("/api/jobs", json={"job": "make-coffee"}).status_code == 422
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))


def test_queueing_13dg_jobs(client: TestClient, engine: Engine) -> None:
    calls = {
        "schedule13-latest": ("carney.sec.schedule13_hourly", {}, {}),
        "schedule13-catch-up": ("carney.sec.schedule13_nightly", {}, {}),
        "schedule13-bootstrap": ("carney.sec.schedule13_bootstrap", {"days": 30}, {"days": 30}),
        "schedule13-backfill": (
            "carney.sec.schedule13_backfill",
            {"since": "2024-01-01", "until": None, "force": False},
            {"since": "2024-01-01"},
        ),
        "schedule13-reparse": (
            "carney.sec.schedule13_reparse",
            {"failed": True, "outdated": False},
            {},
        ),
        "schedule13-retry": ("carney.sec.schedule13_retry", {"error_ids": None}, {}),
    }
    for job, (task, args, body) in calls.items():
        response = client.post("/api/jobs", json={"job": job, **body})
        assert response.status_code == 201, response.text
        found = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
        queued = found[response.json()["job_id"]]
        assert (queued["task_name"], queued["args"]) == (task, {**args, "triggered_by": "ui"})
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))


def test_queueing_144_jobs(client: TestClient, engine: Engine) -> None:
    calls = {
        "form144-latest": ("carney.sec.form144_hourly", {}, {}),
        "form144-catch-up": ("carney.sec.form144_nightly", {}, {}),
        "form144-bootstrap": ("carney.sec.form144_bootstrap", {"days": 30}, {"days": 30}),
        "form144-backfill": (
            "carney.sec.form144_backfill",
            {"since": "2024-01-01", "until": None, "force": False},
            {"since": "2024-01-01"},
        ),
        "form144-reparse": (
            "carney.sec.form144_reparse",
            {"failed": True, "outdated": False},
            {},
        ),
        "form144-retry": ("carney.sec.form144_retry", {"error_ids": None}, {}),
    }
    for job, (task, args, body) in calls.items():
        response = client.post("/api/jobs", json={"job": job, **body})
        assert response.status_code == 201, response.text
        found = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
        queued = found[response.json()["job_id"]]
        assert (queued["task_name"], queued["args"]) == (task, {**args, "triggered_by": "ui"})
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))


def test_queueing_13f_jobs(client: TestClient, engine: Engine) -> None:
    calls = {
        "form13f-latest": ("carney.sec.form13f_hourly", {}),
        "form13f-catch-up": ("carney.sec.form13f_nightly", {}),
        "form13f-bootstrap": ("carney.sec.form13f_bootstrap", {"months": 3}),
        "form13f-backfill": (
            "carney.sec.form13f_backfill",
            {"since": "2024-01-01", "until": None, "force": False},
        ),
        "form13f-reparse": ("carney.sec.form13f_reparse", {"failed": False, "outdated": True}),
        "cusips-map": ("carney.cusips.map", {"retry_not_found": True, "cusips": ["12769G100"]}),
        "form13f-rebuild": (
            "carney.sec.form13f_rebuild",
            {"quarters": ["2026-03-31"], "everything": False},
        ),
    }
    bodies = {
        "form13f-bootstrap": {"months": 3},
        "form13f-backfill": {"since": "2024-01-01"},
        "form13f-reparse": {"failed": False, "outdated": True},
        "cusips-map": {"retry_not_found": True, "cusips": ["12769g100 "]},
        # Any day of a quarter names it.
        "form13f-rebuild": {"quarters": ["2026-02-14", "2026-03-31"]},
    }
    queued = {}
    for job in calls:
        response = client.post("/api/jobs", json={"job": job, **bodies.get(job, {})})
        assert response.status_code == 201, response.text
        assert response.json()["job_ids"] == [response.json()["job_id"]]
        queued[job] = response.json()["job_id"]
    active = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
    for job, (task, args) in calls.items():
        assert active[queued[job]]["task_name"] == task
        assert active[queued[job]]["args"] == {**args, "triggered_by": "ui"}
    assert (
        client.post("/api/jobs", json={"job": "form13f-bootstrap", "months": 0}).status_code == 422
    )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM procrastinate_jobs"))


def test_queueing_congress_jobs(client: TestClient, engine: Engine) -> None:
    calls = {
        "house-latest": ("carney.congress.house_daily", {}),
        "house-bootstrap": ("carney.congress.house_bootstrap", {}),
        "house-backfill": (
            "carney.congress.house_backfill",
            {"since": "2024-01-01", "until": None, "force": True},
        ),
        "house-reparse": ("carney.congress.house_reparse", {"failed": True, "outdated": False}),
        "house-retry": ("carney.congress.house_retry", {"error_ids": None}),
        "senate-latest": ("carney.congress.senate_daily", {}),
        "senate-bootstrap": ("carney.congress.senate_bootstrap", {}),
        "senate-backfill": (
            "carney.congress.senate_backfill",
            {"since": None, "until": None, "force": False},
        ),
        "senate-reparse": ("carney.congress.senate_reparse", {"failed": False, "outdated": True}),
        "senate-retry": ("carney.congress.senate_retry", {"error_ids": [1]}),
        "congress-members": ("carney.congress.members", {}),
    }
    bodies = {
        "house-backfill": {"since": "2024-01-01", "force": True},
        "senate-reparse": {"failed": False, "outdated": True},
        "senate-retry": {"failure_ids": [1]},
    }
    try:
        queued = {}
        for job in calls:
            response = client.post("/api/jobs", json={"job": job, **bodies.get(job, {})})
            assert response.status_code == 201, response.text
            queued[job] = response.json()["job_id"]
        active = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
        for job, (task, args) in calls.items():
            assert active[queued[job]]["task_name"] == task
            assert active[queued[job]]["args"] == {**args, "triggered_by": "ui"}
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM procrastinate_jobs"))


def test_retry_queues_one_job_per_source(client: TestClient, engine: Engine) -> None:
    with Session(engine) as session:
        record_failure(
            session, source="sec-13f", document_key="X-13F", stage="fetch", error="gone (404)"
        )
        session.commit()
        ids = dict(session.execute(select(ParseError.document_key, ParseError.id)).all())
    try:
        both = client.post(
            "/api/jobs", json={"job": "retry", "failure_ids": [ids["X-1"], ids["X-13F"]]}
        )
        assert both.status_code == 201, both.text
        active = {j["id"]: j for j in client.get("/api/jobs", params={"active": True}).json()}
        assert {
            active[job_id]["task_name"]: active[job_id]["args"]["error_ids"]
            for job_id in both.json()["job_ids"]
        } == {
            "carney.sec.insider_retry": [ids["X-1"]],
            "carney.sec.form13f_retry": [ids["X-13F"]],
        }
        # Both are queued already.
        assert client.post("/api/jobs", json={"job": "retry"}).status_code == 409
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM procrastinate_jobs"))

        every = client.post("/api/jobs", json={"job": "retry"}).json()
        args = [a["args"]["error_ids"] for a in client.get("/api/jobs").json()]
        assert (len(every["job_ids"]), args) == (2, [None, None])
        nothing = client.post("/api/jobs", json={"job": "retry", "failure_ids": [999999]})
        assert nothing.status_code == 422
    finally:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM procrastinate_jobs"))
            conn.execute(text("DELETE FROM parse_error WHERE id = :id"), {"id": ids["X-13F"]})
