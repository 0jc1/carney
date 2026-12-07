"""The price pipeline against PostgreSQL, with fake providers (no network)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from carney.config import Settings
from carney.db.models import CorporateAction, Issuer, IssuerTicker, PriceBar, PriceSeries, Security
from carney.ingest.runs import Run, start_run
from carney.sources.prices.base import (
    Action,
    Bar,
    History,
    NoPriceDataError,
    ProviderError,
    QuotaExceededError,
)
from carney.sources.prices.ingest import (
    FilingCheck,
    PricesContext,
    check_against_filings,
    due_securities,
    sync_securities,
    update_prices,
)
from carney.sources.prices.tickers import parse_company_tickers
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.ownership.loader import load_filings
from tests.support import make_filing

pytestmark = pytest.mark.db

#: Monday 4 March 2024, after the close.
EVENING = datetime.combine(date(2024, 3, 4), time(20, 0), tzinfo=EASTERN)
FILED = date(2024, 2, 1)
BENCHMARKS = ["SPY", "IWM", "QQQ"]  # the default


def weekdays(start: date, end: date) -> list[date]:
    days, day = [], start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def series(
    start: date = date(2019, 12, 2), end: date = date(2024, 3, 4), price: float = 10.0
) -> list[Bar]:
    return [
        Bar(d, price, price * 1.02, price * 0.98, price + (i % 5) * 0.01, 1000 + i)
        for i, d in enumerate(weekdays(start, end))
    ]


class FakeProvider:
    def __init__(self, name: str, data: dict[str, History | Exception] | None = None) -> None:
        self.name = name
        self.data = data or {}
        self.calls: list[tuple[str, date, date]] = []

    def fetch(self, ticker: str, start: date, end: date) -> History:
        self.calls.append((ticker, start, end))
        item = self.data.get(ticker, NoPriceDataError(f"{ticker} unknown"))
        if isinstance(item, Exception):
            raise item
        bars = [b for b in item.bars if start <= b.date <= end]
        if not bars:
            raise NoPriceDataError(f"{ticker}: nothing in range")
        actions = [a for a in item.actions if start <= a.date <= end]
        return History(self.name, bars, actions)

    def close(self) -> None:
        pass


def listing(*rows: tuple[int, str, str]) -> bytes:
    return json.dumps(
        {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [[cik, name, ticker, "Nasdaq"] for cik, name, ticker in rows],
        }
    ).encode()


@pytest.fixture
def companies(clean_db: Engine) -> Engine:
    """Issuer 1 (AAA, listed), 2 (BBB, delisted), 3 (CCC in filings, CCCN on SEC's list)."""
    with Session(clean_db) as session:
        load_filings(
            session,
            [
                make_filing(
                    "0000000001-24-000001", issuer_cik="0000000001", ticker="AAA", filed=FILED
                ),
                make_filing(
                    "0000000002-24-000001",
                    issuer_cik="0000000002",
                    issuer_name="Bee Co",
                    ticker="NASDAQ:BBB",
                    filed=FILED,
                ),
                make_filing(
                    "0000000003-24-000001",
                    issuer_cik="0000000003",
                    issuer_name="Sea Co",
                    ticker="CCC",
                    filed=FILED,
                ),
            ],
        )
        session.commit()
    return clean_db


SEC_LIST = listing(
    (1, "Test Co", "AAA"),
    (999, "SPDR S&P 500 ETF Trust", "SPY"),
    (1, "Test Co", "AAA.B"),
    (3, "Sea Co", "CCCN"),
)


def sync(engine: Engine, content: bytes = SEC_LIST, today: date = date(2024, 3, 4)) -> dict:
    with Session(engine) as session, session.begin():
        return sync_securities(
            session, parse_company_tickers(content), today=today, benchmarks=BENCHMARKS
        )


def securities(engine: Engine) -> dict[str, tuple]:
    with Session(engine) as session:
        rows = session.execute(
            select(
                Security.ticker,
                Issuer.cik,
                Security.ticker_source,
                Security.listed,
                Security.is_primary,
            )
            .outerjoin(Issuer, Issuer.id == Security.issuer_id)
            .order_by(Security.ticker)
        ).all()
    return {row[0]: tuple(row[1:]) for row in rows}


def test_securities_come_from_sec_s_list_filings_and_benchmarks(companies: Engine) -> None:
    counts = sync(companies)
    assert counts["securities_added"] == 7
    assert securities(companies) == {
        "AAA": ("0000000001", "company_tickers", True, True),
        "AAA-B": ("0000000001", "company_tickers", True, False),
        "BBB": ("0000000002", "form345", False, True),
        "CCCN": ("0000000003", "company_tickers", True, True),
        "IWM": (None, "config", True, True),
        "QQQ": (None, "config", True, True),
        "SPY": (None, "company_tickers", True, True),
    }
    with Session(companies) as session:
        # SEC's current ticker becomes the company's ticker, and joins its history (ID-2).
        assert session.scalar(select(Issuer.ticker).where(Issuer.cik == "0000000003")) == "CCCN"
        assert set(
            session.execute(
                select(IssuerTicker.ticker, IssuerTicker.source)
                .join(Issuer)
                .where(Issuer.cik == "0000000003")
            ).all()
        ) == {("CCC", "form345"), ("CCCN", "company_tickers")}

    # A class dropped from SEC's list is no longer listed; nothing is added twice.
    counts = sync(companies, listing((1, "Test Co", "AAA"), (3, "Sea Co", "CCCN")))
    assert counts == {"securities_added": 0, "tickers_reassigned": 0, "delisted": 2}
    assert securities(companies)["AAA-B"][2] is False

    # A company that lists again replaces the ticker guessed from its filings.
    sync(companies, listing((1, "Test Co", "AAA"), (2, "Bee Co", "BEE")))
    tickers = securities(companies)
    assert "BBB" not in tickers
    assert tickers["BEE"] == ("0000000002", "company_tickers", True, True)


def test_a_ticker_taken_over_by_another_company_loses_its_prices(companies: Engine) -> None:
    sync(companies)
    with Session(companies) as session, session.begin():
        security_id = session.scalar(select(Security.id).where(Security.ticker == "AAA"))
        session.add(
            PriceBar(
                security_id=security_id,
                date=date(2024, 1, 2),
                close=1.0,
                adj_close=1.0,
                provider="yahoo",
            )
        )
    counts = sync(companies, listing((3, "Sea Co", "AAA")))
    assert counts["tickers_reassigned"] == 1
    assert securities(companies)["AAA"][0] == "0000000003"
    with Session(companies) as session:
        assert (
            session.scalar(select(PriceBar.close).where(PriceBar.security_id == security_id))
            is None
        )


def make_ctx(
    engine: Engine, settings: Settings, *providers: FakeProvider, now: datetime = EVENING
) -> PricesContext:
    return PricesContext(
        settings=settings,
        engine=engine,
        sessions=sessionmaker(bind=engine, expire_on_commit=False),
        providers=list(providers),
        now_override=now,
    )


def run_update(ctx: PricesContext, **kwargs: object) -> Run:
    with start_run(ctx.engine, source="prices", kind="update", triggered_by="test") as run:
        update_prices(ctx, run, refresh_listing=False, **kwargs)  # type: ignore[arg-type]
    return run


def price_series(engine: Engine) -> dict[str, PriceSeries]:
    with Session(engine) as session:
        rows = session.execute(select(Security.ticker, PriceSeries).join(PriceSeries)).all()
        session.expunge_all()
    return dict(rows)  # type: ignore[arg-type]


def bars(engine: Engine, ticker: str) -> list[PriceBar]:
    with Session(engine) as session:
        rows = list(
            session.scalars(
                select(PriceBar)
                .join(Security)
                .where(Security.ticker == ticker)
                .order_by(PriceBar.date)
            )
        )
        session.expunge_all()
    return rows


def split_history() -> History:
    """AAA: $100 as traded, a 2-for-1 split on 2022-06-01 ($50 after), a $1 dividend on
    2023-01-03."""
    before = series(end=date(2022, 5, 31), price=100.0)
    after = series(start=date(2022, 6, 1), price=50.0)
    return History(
        "fake",
        before + after,
        [Action(date(2022, 6, 1), "split", 2.0), Action(date(2023, 1, 3), "dividend", 1.0)],
    )


def test_a_full_history_is_stored_as_traded_with_adjusted_closes(
    companies: Engine, settings: Settings
) -> None:
    sync(companies)
    yahoo = FakeProvider("yahoo", {"AAA": split_history(), "SPY": History("x", series())})
    run = run_update(make_ctx(companies, settings, yahoo))

    assert ("AAA", date(2019, 12, 2), date(2024, 3, 4)) in yahoo.calls
    stored = price_series(companies)
    aaa = stored["AAA"]
    assert (aaa.status, aaa.provider, aaa.first_date, aaa.last_date) == (
        "ok",
        "yahoo",
        date(2019, 12, 2),
        date(2024, 3, 4),
    )
    assert aaa.bars == len(split_history().bars)
    assert stored["BBB"].status == "no_data"  # PX-4
    assert "unknown" in (stored["BBB"].error or "")
    assert run.stats["no_data"] == 5  # AAA-B, BBB, CCCN, IWM, QQQ

    rows = {b.date: b for b in bars(companies, "AAA")}
    last, ex_div_eve, pre_split = (
        rows[date(2024, 3, 4)],
        rows[date(2023, 1, 2)],
        rows[date(2022, 5, 31)],
    )
    assert last.adj_close == pytest.approx(last.close)
    assert pre_split.close == pytest.approx(100.0, abs=0.05)  # as traded
    factor = 1 - 1.0 / ex_div_eve.close
    assert ex_div_eve.adj_close == pytest.approx(ex_div_eve.close * factor)
    assert pre_split.adj_close == pytest.approx(pre_split.close / 2 * factor)
    assert all(not b.flags for b in rows.values())  # a split is not a jump
    with Session(companies) as session:
        assert session.scalar(select(text("count(*)")).select_from(CorporateAction)) == 2


def test_updates_fetch_an_overlap_and_add_new_days(companies: Engine, settings: Settings) -> None:
    sync(companies)
    yahoo = FakeProvider("yahoo", {"AAA": History("x", series())})
    run_update(make_ctx(companies, settings, yahoo), tickers=["AAA"])

    yahoo.data["AAA"] = History("x", series(end=date(2024, 3, 7)))
    yahoo.calls.clear()
    later = EVENING + timedelta(days=3)
    run = run_update(make_ctx(companies, settings, yahoo, now=later))
    assert ("AAA", date(2024, 2, 23), date(2024, 3, 7)) in yahoo.calls
    assert run.stats["bars_added"] == 3
    assert price_series(companies)["AAA"].last_date == date(2024, 3, 7)

    # Up to date: not asked again the same evening.
    yahoo.calls.clear()
    run_update(make_ctx(companies, settings, yahoo, now=later + timedelta(hours=1)))
    assert [c for c in yahoo.calls if c[0] == "AAA"] == []


def test_a_revised_history_is_fetched_again_and_replaced(
    companies: Engine, settings: Settings
) -> None:
    sync(companies)
    yahoo = FakeProvider("yahoo", {"AAA": History("x", series())})
    run_update(make_ctx(companies, settings, yahoo), tickers=["AAA"])

    # The provider now reports a 2-for-1 split we never saw: every stored day is wrong.
    revised = [replace(b, close=b.close / 2) for b in series(end=date(2024, 3, 7))]
    yahoo.data["AAA"] = History("x", revised)
    run = run_update(
        make_ctx(companies, settings, yahoo, now=EVENING + timedelta(days=3)), tickers=["AAA"]
    )
    assert run.stats["revised"] == 1
    stored = bars(companies, "AAA")
    assert stored[0].close == pytest.approx(revised[0].close)
    assert len(stored) == len(revised)


def test_bars_of_today_wait_for_the_close(companies: Engine, settings: Settings) -> None:
    sync(companies)
    yahoo = FakeProvider("yahoo", {"AAA": History("x", series())})
    afternoon = EVENING.replace(hour=15)
    run_update(make_ctx(companies, settings, yahoo, now=afternoon), tickers=["AAA"])
    assert price_series(companies)["AAA"].last_date == date(2024, 3, 1)


def test_fallback_providers_serve_listed_securities_only(
    companies: Engine, settings: Settings
) -> None:
    sync(companies)
    yahoo = FakeProvider("yahoo")
    tiingo = FakeProvider("tiingo", {t: History("x", series()) for t in ("AAA", "BBB")})
    run_update(make_ctx(companies, settings, yahoo, tiingo))
    stored = price_series(companies)
    assert (stored["AAA"].status, stored["AAA"].provider) == ("ok", "tiingo")
    assert stored["BBB"].status == "no_data"  # delisted: not worth a fallback request
    assert "BBB" not in {c[0] for c in tiingo.calls}


def test_a_failing_provider_is_dropped_for_the_rest_of_the_run(
    companies: Engine, settings: Settings
) -> None:
    sync(companies)
    with Session(companies) as session, session.begin():
        for i in range(6):
            session.add(Security(ticker=f"L{i}", ticker_source="company_tickers", listed=True))
    broken = FakeProvider("yahoo", {f"L{i}": ProviderError("down") for i in range(6)})
    tiingo = FakeProvider("tiingo", {f"L{i}": History("x", series()) for i in range(6)})
    ctx = make_ctx(companies, settings, broken, tiingo)
    run_update(ctx, tickers=[f"L{i}" for i in range(6)])
    assert len(broken.calls) == 5
    assert ctx.disabled == {"yahoo"}
    assert {s.provider for t, s in price_series(companies).items() if t.startswith("L")} == {
        "tiingo"
    }

    quota = FakeProvider("tiingo", {"AAA": QuotaExceededError("used up")})
    ctx = make_ctx(companies, settings, quota)
    run = run_update(ctx, tickers=["AAA", "SPY"])
    assert ctx.disabled == {"tiingo"}
    assert run.stats["stopped"].startswith("every price provider is failing")
    stored = price_series(companies)["AAA"]
    assert (stored.status, stored.failures) == ("failed", 1)


def test_due_securities(companies: Engine, settings: Settings) -> None:
    sync(companies)
    yahoo = FakeProvider(
        "yahoo", {"AAA": History("x", series()), "BBB": History("x", series(end=date(2024, 1, 31)))}
    )
    ctx = make_ctx(companies, settings, yahoo)
    run_update(ctx)

    def due(now: datetime) -> set[str]:
        with Session(companies) as session:
            return {
                d.ticker for d in due_securities(session, make_ctx(companies, settings, now=now))
            }

    assert due(EVENING + timedelta(hours=13)) == set()  # all tried this evening
    next_evening = EVENING + timedelta(days=1)
    # AAA is listed and a day behind; BBB is delisted (its history is final); the rest have
    # no data and wait a week (listed) or a month.
    assert due(next_evening) == {"AAA"}
    assert due(EVENING + timedelta(days=8)) == {"AAA", "AAA-B", "CCCN", "IWM", "QQQ", "SPY"}
    assert "BBB" not in due(EVENING + timedelta(days=31))


def test_filing_prices_are_checked_against_the_day_s_range(
    companies: Engine, settings: Settings
) -> None:
    with Session(companies) as session:
        trades = [
            make_filing(
                f"0000000001-24-0000{i}", issuer_cik="0000000001", ticker="AAA", filed=d, price="10"
            )
            for i, d in enumerate(weekdays(date(2024, 2, 5), date(2024, 2, 9)), start=10)
        ] + [
            make_filing(
                f"0000000003-24-0000{i}", issuer_cik="0000000003", ticker="CCC", filed=d, price="10"
            )
            for i, d in enumerate(weekdays(date(2024, 2, 5), date(2024, 2, 9)), start=10)
        ]
        # One AAA purchase at twice the day's price.
        trades.append(
            make_filing(
                OFF_MARKET,
                issuer_cik="0000000001",
                ticker="AAA",
                filed=date(2024, 2, 7),
                price="20",
            )
        )
        load_filings(session, trades)
        session.commit()
    sync(companies)
    yahoo = FakeProvider(
        "yahoo", {"AAA": History("x", series()), "CCCN": History("x", series(price=50.0))}
    )
    run = run_update(make_ctx(companies, settings, yahoo))
    stored = price_series(companies)

    def check(ticker: str) -> tuple[int, int, bool]:
        return stored[ticker].trades_checked, stored[ticker].trades_off, stored[ticker].mismatch

    # Six $10 purchases each (the fixture's own and five more) and AAA's $20 one: AAA trades
    # around $10, while CCCN's prices (around $50) belong to something else.
    assert check("AAA") == (7, 1, False)
    assert check("CCCN") == (6, 6, True)
    assert (run.stats["mismatched"], run.stats["off_market"]) == (1, 1)
    # Only the $20 trade is flagged; CCC's trades aren't, since its prices are the suspects.
    assert flagged(companies) == {OFF_MARKET: ["off_market"]}

    # Corrected (an amendment, say): the flag goes, and checking again changes nothing.
    with Session(companies) as session:
        session.execute(
            text(
                "UPDATE insider_txn SET price = 10 FROM filing "
                "WHERE filing.id = insider_txn.filing_id AND filing.accession = :accession"
            ),
            {"accession": OFF_MARKET},
        )
        assert check_against_filings(session) == FilingCheck(mismatched=1, off_market=0)
        assert check_against_filings(session) == FilingCheck(mismatched=1, off_market=0)
        session.commit()
    assert flagged(companies) == {}


OFF_MARKET = "0000000001-24-000099"


def flagged(engine: Engine) -> dict[str, list[str]]:
    with Session(engine) as session:
        rows = session.execute(
            text(
                "SELECT f.accession, t.flags FROM insider_txn t JOIN filing f ON f.id = t.filing_id "
                "WHERE cardinality(t.flags) > 0"
            )
        ).all()
    return {accession: list(flags) for accession, flags in rows}
