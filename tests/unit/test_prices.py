"""Price providers, adjustments and checks, without a database or network."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pandas as pd
import pytest
from pydantic import ValidationError

from carney.config import PriceSettings
from carney.net.ratelimit import LocalRateLimiter
from carney.sources.prices.adjust import bar_flags, split_adjusted, total_return_closes
from carney.sources.prices.base import Action, Bar, NoPriceDataError, QuotaExceededError
from carney.sources.prices.tickers import clean_ticker, parse_company_tickers, sec_symbol
from carney.sources.prices.tiingo import TiingoProvider, history_from_json
from carney.sources.prices.yahoo import _status_code, history_from_frame


def yahoo_frame() -> pd.DataFrame:
    """yfinance's AAPL output around the 2020 4-for-1 split, with a dividend added on 08-27."""
    index = pd.DatetimeIndex(
        ["2020-08-26", "2020-08-27", "2020-08-28", "2020-08-31", "2020-09-01"],
        tz="America/New_York",
    )
    return pd.DataFrame(
        {
            "Open": [126.18, 127.142502, 126.012497, 127.580002, 132.759995],
            "High": [126.9925, 127.485001, 126.442497, 131.0, 134.800003],
            "Low": [125.082497, 123.832497, 124.577499, 126.0, 130.529999],
            "Close": [126.522499, 125.010002, 124.807503, 129.039993, 134.179993],
            "Adj Close": [0.0] * 5,
            "Volume": [163022400, 155552400, 187630000, 225702700, 151948100],
            "Dividends": [0.0, 0.205, 0.0, 0.0, 0.0],
            "Stock Splits": [0.0, 0.0, 0.0, 4.0, 0.0],
        },
        index=index,
    )


def test_yahoo_prices_are_converted_back_to_as_traded() -> None:
    history = history_from_frame(yahoo_frame())
    by_date = {b.date: b for b in history.bars}
    before = by_date[date(2020, 8, 28)]
    assert before.close == pytest.approx(499.23, abs=0.001)
    assert before.open == pytest.approx(504.05, abs=0.001)
    assert before.volume == 46907500
    after = by_date[date(2020, 8, 31)]
    assert after.close == pytest.approx(129.04, abs=0.001)
    assert after.volume == 225702700
    assert history.actions == [
        Action(date(2020, 8, 27), "dividend", pytest.approx(0.82)),
        Action(date(2020, 8, 31), "split", 4.0),
    ]


def test_yahoo_rows_without_a_close_only_carry_actions() -> None:
    frame = yahoo_frame()
    frame.loc[frame.index[1], ["Open", "High", "Low", "Close", "Volume"]] = float("nan")
    history = history_from_frame(frame)
    assert date(2020, 8, 27) not in {b.date for b in history.bars}
    assert any(a.kind == "dividend" for a in history.actions)


def test_yahoo_http_status_is_read_from_errors() -> None:
    assert _status_code(RuntimeError("HTTP Error 404: ")) == 404
    assert _status_code(RuntimeError("something else")) is None


def test_total_return_matches_yahoo_adjusted_close() -> None:
    # AAPL as traded, with the 2020 split and the dividends around it.
    dates = [date(2020, 8, 6), date(2020, 8, 7), date(2020, 8, 28), date(2020, 8, 31)]
    closes = [455.61, 444.45, 499.23, 129.04]
    actions = [
        Action(date(2020, 8, 7), "dividend", 0.82),
        Action(date(2020, 8, 31), "split", 4.0),
    ]
    adjusted = total_return_closes(dates, closes, actions)
    assert adjusted[3] == pytest.approx(129.04)
    assert adjusted[2] == pytest.approx(499.23 / 4)
    # Before the ex-date: scaled by 1 - 0.82 / 455.61.
    assert adjusted[0] == pytest.approx(455.61 / 4 * (1 - 0.82 / 455.61))
    assert adjusted[1] == pytest.approx(444.45 / 4)


def test_bad_dividends_are_ignored() -> None:
    dates = [date(2024, 1, 2), date(2024, 1, 3)]
    adjusted = total_return_closes(
        dates, [10.0, 10.0], [Action(date(2024, 1, 3), "dividend", 50.0)]
    )
    assert adjusted == [10.0, 10.0]


def test_split_adjusted_bars_are_continuous() -> None:
    bars = [
        Bar(date(2020, 8, 28), 504.0, 505.0, 498.0, 499.23, 46907500),
        Bar(date(2020, 8, 31), 127.58, 131.0, 126.0, 129.04, 225702700),
    ]
    adjusted = split_adjusted(bars, [Action(date(2020, 8, 31), "split", 4.0)])
    assert adjusted[0].close == pytest.approx(124.8075)
    assert adjusted[0].volume == 187630000
    assert adjusted[1] == bars[1]


def test_bar_flags() -> None:
    previous = Bar(date(2024, 1, 2), 10, 11, 9, 10, 100)
    bars = [
        Bar(date(2024, 1, 3), 10, 11, 0, 0, 100),  # nonpositive; no jump from a zero
        Bar(date(2024, 1, 4), 10, 9, 11, 10, 100),  # high below low
        Bar(date(2024, 1, 5), 10, 30, 10, 25, 100),  # +150%
        Bar(date(2024, 1, 16), 25, 26, 24, 25, 100),  # 11 days later
        Bar(date(2024, 1, 17), 6, 7, 6, 6.25, 100),  # a 4-for-1 split: no jump
    ]
    flags = bar_flags(
        bars,
        [Action(date(2024, 1, 17), "split", 4.0)],
        jump_threshold=0.5,
        previous=previous,
    )
    assert flags == [["nonpositive"], ["inconsistent"], ["jump"], ["gap"], []]


def test_clean_ticker() -> None:
    cases = {
        "AAPL": "AAPL",
        "brk.b": "BRK-B",
        "(SIRI)": "SIRI",
        "NASDAQ:DHC": "DHC",
        "NYSE American: ABC": "ABC",
        "GEF, GEF-B": "GEF",
        "MOGA/MOGB": "MOGA",
        "ANGPA/B": "ANGPA-B",
        "ASX:CRN": None,
        "[NONE]": None,
        "N/A": None,
        "627930100": None,
        "ICR.PR.A": None,
        "": None,
    }
    assert {raw: clean_ticker(raw) for raw in cases} == cases
    assert sec_symbol("bf.b") == "BF-B"


def test_company_tickers_mark_each_company_s_main_class() -> None:
    content = json.dumps(
        {
            "fields": ["cik", "name", "ticker", "exchange"],
            "data": [
                [1652044, "Alphabet Inc.", "GOOGL", "Nasdaq"],
                [320193, "Apple Inc.", "AAPL", "Nasdaq"],
                [1652044, "Alphabet Inc.", "GOOG", "Nasdaq"],
                [1067983, "BERKSHIRE HATHAWAY INC", "BRK.B", "NYSE"],
                [320193, "Apple Inc.", "AAPL", "Nasdaq"],  # duplicate
                [999, "No Ticker", None, None],
            ],
        }
    ).encode()
    rows = parse_company_tickers(content)
    assert [(r.cik, r.ticker, r.primary) for r in rows] == [
        ("0001652044", "GOOGL", True),
        ("0000320193", "AAPL", True),
        ("0001652044", "GOOG", False),
        ("0001067983", "BRK-B", True),
    ]


TIINGO_ROWS = [
    {
        "date": "2020-08-28T00:00:00.000Z",
        "open": 504.05,
        "high": 505.77,
        "low": 498.31,
        "close": 499.23,
        "volume": 46907479,
        "divCash": 0.0,
        "splitFactor": 1.0,
    },
    {
        "date": "2020-08-31T00:00:00.000Z",
        "open": 127.58,
        "high": 131.0,
        "low": 126.0,
        "close": 129.04,
        "volume": 225702700,
        "divCash": 0.0,
        "splitFactor": 4.0,
    },
]


def test_tiingo_json_is_already_as_traded() -> None:
    history = history_from_json(TIINGO_ROWS)
    assert [b.close for b in history.bars] == [499.23, 129.04]
    assert history.actions == [Action(date(2020, 8, 31), "split", 4.0)]


def tiingo(handler: httpx.MockTransport) -> TiingoProvider:
    return TiingoProvider(
        "secret-key", LocalRateLimiter(1000), transport=handler, sleep=lambda _: None
    )


def test_tiingo_sends_the_key_in_a_header_only() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=TIINGO_ROWS)

    provider = tiingo(httpx.MockTransport(handle))
    history = provider.fetch("BRK-B", date(2020, 8, 28), date(2020, 8, 31))
    assert len(history.bars) == 2
    assert seen[0].headers["authorization"] == "Token secret-key"
    assert "secret-key" not in str(seen[0].url)
    assert seen[0].url.path == "/tiingo/daily/brk-b/prices"
    assert seen[0].url.params["startDate"] == "2020-08-28"


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, NoPriceDataError), (429, QuotaExceededError)],
)
def test_tiingo_errors(status: int, error: type[Exception]) -> None:
    provider = tiingo(httpx.MockTransport(lambda request: httpx.Response(status, json={})))
    with pytest.raises(error):
        provider.fetch("ZZZZ", date(2024, 1, 1), date(2024, 1, 31))


def test_tiingo_empty_answer_means_no_data() -> None:
    provider = tiingo(httpx.MockTransport(lambda request: httpx.Response(200, json=[])))
    with pytest.raises(NoPriceDataError):
        provider.fetch("AAPL", date(2024, 1, 1), date(2024, 1, 2))


def test_price_provider_settings() -> None:
    settings = PriceSettings(providers=["Yahoo", "tiingo", "yahoo"], benchmarks=["spy", "brk.b"])
    assert settings.providers == ["yahoo", "tiingo"]
    assert settings.benchmarks == ["SPY", "BRK-B"]
    with pytest.raises(ValidationError, match="Stooq now blocks scripted downloads"):
        PriceSettings(providers=["stooq", "yahoo"])
    with pytest.raises(ValidationError, match="unknown price provider"):
        PriceSettings(providers=["bloomberg"])
    with pytest.raises(ValidationError, match="at least one"):
        PriceSettings(providers=[])
