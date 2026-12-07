"""Tickers: SEC's list of current tickers, and the free-text symbols reported in filings.

SEC publishes every company's current tickers in ``company_tickers_exchange.json`` (DS-2), ordered
roughly by size, a company's main share class first. That is the authority for listed companies.
Filings carry whatever the filer typed ("NASDAQ:DHC", "GEF, GEF-B", "[NONE]"); those are cleaned
up and used only for companies no longer in SEC's list.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"

_SYMBOL = re.compile(r"^[A-Z]{1,6}(-[A-Z]{1,3})?$")
_US_EXCHANGE = re.compile(
    r"^(NASDAQ(GS|GM|CM)?|NYSE(\s*(AMERICAN|MKT|ARCA))?|AMEX|OTC(QX|QB|MKTS|BB)?|CBOE|BATS)\s*:\s*"
)
#: A symbol on a foreign exchange says nothing about US prices.
_FOREIGN_EXCHANGE = re.compile(r"^[A-Z]{2,6}\s*:")
_PLACEHOLDERS = {"NONE", "NA", "N/A", "NULL", "TBD", "PRIVATE", "NOTICKER"}


@dataclass(frozen=True)
class ListedTicker:
    cik: str
    name: str
    ticker: str
    exchange: str | None
    #: The company's first ticker in SEC's list: its main share class.
    primary: bool


def sec_symbol(raw: str) -> str:
    """Upper case, with a dash before a share class (BRK.B, BRK/B -> BRK-B)."""
    return re.sub(r"[./]", "-", raw.strip().upper())


def clean_ticker(raw: str | None) -> str | None:
    """A usable symbol from a ticker typed into a filing, or None."""
    if not raw:
        return None
    text = raw.strip().upper().strip("()[]{}\"'")
    text = _US_EXCHANGE.sub("", text)
    if _FOREIGN_EXCHANGE.match(text):
        return None
    if text.replace(" ", "").replace("/", "") in _PLACEHOLDERS:
        return None
    # A list of classes ("GEF, GEF-B", "BIO BIOB", "MOGA/MOGB"): the first one.
    first = re.split(r"[,;\s]+|/(?=[A-Z]{2,})", text)[0]
    symbol = sec_symbol(first)
    return symbol if _SYMBOL.match(symbol) else None


def parse_company_tickers(content: bytes) -> list[ListedTicker]:
    """SEC's ``company_tickers_exchange.json``: {"fields": [...], "data": [[cik, name, ticker,
    exchange], ...]}."""
    document = json.loads(content)
    fields = document["fields"]
    at = {name: fields.index(name) for name in ("cik", "name", "ticker", "exchange")}
    seen_cik: set[str] = set()
    seen_ticker: set[str] = set()
    rows = []
    for row in document["data"]:
        if row[at["ticker"]] is None or row[at["cik"]] is None:
            continue
        ticker = sec_symbol(str(row[at["ticker"]]))
        if not ticker or ticker in seen_ticker or len(ticker) > 16:
            continue
        cik = str(int(row[at["cik"]])).zfill(10)
        seen_ticker.add(ticker)
        rows.append(
            ListedTicker(
                cik=cik,
                name=str(row[at["name"]] or ""),
                ticker=ticker,
                exchange=(row[at["exchange"]] or None),
                primary=cik not in seen_cik,
            )
        )
        seen_cik.add(cik)
    return rows
