"""Reported assets to securities, offline (ID-3)."""

from __future__ import annotations

from datetime import date

import pytest

from carney.sources.congress.securities import (
    CLASS,
    HIGH,
    HISTORY,
    LOW,
    NAME,
    STATED,
    company_name,
    resolve,
    ticker_name_agrees,
)
from carney.sources.identifiers.mapping import Directory
from carney.sources.prices.tickers import ListedTicker


def listed(cik: str, name: str, ticker: str, primary: bool = True) -> ListedTicker:
    return ListedTicker(
        cik=cik.zfill(10), name=name, ticker=ticker, exchange="NYSE", primary=primary
    )


@pytest.fixture
def directory() -> Directory:
    found = Directory(
        listing=[
            listed("320193", "Apple Inc.", "AAPL"),
            listed("1067983", "BERKSHIRE HATHAWAY INC", "BRK-B"),
            listed("316709", "SCHWAB CHARLES CORP", "SCHW"),
            listed("40545", "GENERAL ELECTRIC CO", "GE"),
            listed("1041130", "SPDR DOW JONES INDUSTRIAL AVERAGE ETF TRUST", "DIA"),
            listed("1633917", "PayPal Holdings, Inc.", "PYPL"),
            listed("999", "Other Company Now Using It", "OLDT"),
        ],
        today=date(2026, 12, 8),
    )
    # A company that used OLDT before it was reused, known from its filings.
    found.issuers["0000000777"] = (7, "Old Ticker Corp", "OLDT")
    found.history["OLDT"].add("0000000777")
    return found


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Apple Inc. - Common Stock (AAPL)", "Apple Inc."),
        ("Berkshire Hathaway Inc. New Common Stock (BRK.B)", "Berkshire Hathaway Inc."),
        ("DIA - State Street SPDR Dow Jones Indust Avg ETF Trust NYSEARCA: DIA",
         "State Street SPDR Dow Jones Indust Avg ETF Trust"),
        ("Meta Platforms, Inc. - Class A Common Stock (META)", "Meta Platforms, Inc."),
        ("Invesco QQQ", "Invesco QQQ"),
        ("", None),
    ],
)  # fmt: skip
def test_company_names(text: str, name: str | None) -> None:
    assert company_name(text) == name


def test_names_of_a_stated_tickers_company() -> None:
    assert ticker_name_agrees("SCHWAB CHARLES CORP", ["Charles Schwab Corporation"])
    assert ticker_name_agrees("BERKLEY W R CORP", ["W.R. Berkley Corporation"])
    assert not ticker_name_agrees("GENERAL ELECTRIC CO", ["GE Aerospace"])
    # Generic words alone don't make two companies one.
    assert not ticker_name_agrees("FIRST FINANCIAL BANCORP", ["United Financial Bancorp"])


def test_resolutions(directory: Directory) -> None:
    def outcome(cls, ticker, text):
        found = resolve(cls, ticker, text, directory)
        return found.status, found.method, found.confidence, found.ticker, found.cik

    assert outcome("stock", "AAPL", "Apple Inc. - Common Stock (AAPL)") == (
        "mapped", STATED, HIGH, "AAPL", "0000320193",
    )  # fmt: skip
    assert outcome("stock", "SCHW", "Charles Schwab Corporation (SCHW)")[2] == HIGH
    # An option is its underlying's ticker.
    assert outcome("option", "PYPL", "PayPal Holdings, Inc. (PYPL)")[3] == "PYPL"
    # The ticker's company is named differently now: kept, at low confidence.
    assert outcome("stock", "GE", "GE Aerospace Common Stock (GE)")[:3] == ("mapped", STATED, LOW)
    # A reused ticker: the company that used it before, from its filings.
    assert outcome("stock", "OLDT", "Old Ticker Corp (OLDT)") == (
        "mapped", HISTORY, HIGH, "OLDT", "0000000777",
    )  # fmt: skip
    # A ticker SEC doesn't list: kept without a company, at low confidence.
    assert outcome("other", "KRSOX", "KKR Real Estate Select Trust Class U (KRSOX)") == (
        "mapped", STATED, LOW, "KRSOX", None,
    )  # fmt: skip
    # Without a ticker, by name.
    assert outcome("stock", None, "Berkshire Hathaway Inc.")[:4] == ("mapped", NAME, LOW, "BRK-B")
    # Treasuries, bonds and crypto are not listed equities.
    for cls in ("government", "bond", "crypto"):
        assert outcome(cls, None, "x")[:2] == ("not_security", CLASS)
    # A fund or partnership without a ticker is probably private; other names wait for review.
    assert outcome("other", None, "Smash Capital Fund II LP")[:3] == ("not_security", CLASS, LOW)
    assert outcome("other", None, "Invesco QQQ")[0] == "unresolved"
    assert outcome("stock", None, "Saronic Technologies")[0] == "unresolved"
