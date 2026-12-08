"""Which of OpenFIGI's listings for a CUSIP gives its US ticker (ID-1).

A CUSIP maps to one listing per exchange worldwide. The US composite listing (exchange code
``US``) of an equity or a preferred carries the ticker US prices are quoted under; failing that,
a listing on one US exchange does. Bonds, foreign-only securities and delisted ones have no usable US ticker: Bloomberg gives
a delisted security a placeholder ticker such as ``1234567D``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from carney.sources.prices.tickers import sec_symbol

COMPOSITE = "US"
#: US exchanges in OpenFIGI's codes: NYSE, NYSE American and Arca, the Nasdaq tiers, Cboe, OTC.
US_EXCHANGES = frozenset(
    {"US", "UN", "UA", "UP", "UW", "UQ", "UR", "UF", "UV", "UD", "UT", "UB", "UC", "UM", "PQ"}
)
#: Market sectors whose US listings are quoted like shares (preferreds included).
EQUITY_SECTORS = frozenset({"Equity", "Pfd"})
#: Bloomberg's tickers for delisted securities: digits, then usually a letter.
_PLACEHOLDER = re.compile(r"^\d{4,}[A-Z]?$")
_TICKER = re.compile(r"^[A-Z0-9]{1,8}(-[A-Z0-9]{1,4})?$")


@dataclass(frozen=True)
class Listing:
    """The fields of an OpenFIGI listing that carney keeps."""

    ticker: str | None
    exchange: str | None
    figi: str | None
    composite_figi: str | None
    share_class_figi: str | None
    security_type: str | None
    market_sector: str | None
    name: str | None
    #: The ticker was a placeholder for a delisted security.
    delisted: bool = False


def _listing(data: dict[str, Any], *, with_ticker: bool) -> Listing:
    raw = data.get("ticker")
    ticker = sec_symbol(raw) if with_ticker and isinstance(raw, str) and raw.strip() else None
    delisted = bool(ticker and _PLACEHOLDER.match(ticker))
    if ticker and (delisted or not _TICKER.match(ticker)):
        ticker = None
    return Listing(
        ticker=ticker,
        exchange=data.get("exchCode"),
        figi=data.get("figi"),
        composite_figi=data.get("compositeFIGI"),
        share_class_figi=data.get("shareClassFIGI"),
        security_type=data.get("securityType") or data.get("securityType2"),
        market_sector=data.get("marketSector"),
        name=data.get("name"),
        delisted=delisted,
    )


def pick_listing(listings: list[dict[str, Any]]) -> Listing | None:
    """The listing to take the ticker from, or a reference listing without a ticker when there
    is no US equity listing; None when there are no listings at all."""
    if not listings:
        return None
    equities = [d for d in listings if d.get("marketSector") in EQUITY_SECTORS]
    for wanted in (
        lambda d: d.get("exchCode") == COMPOSITE,
        lambda d: d.get("exchCode") in US_EXCHANGES,
    ):
        found = [d for d in equities if wanted(d) and d.get("ticker")]
        if found:
            # Several (a share class listed twice): the shortest ticker is the main line.
            best = min(found, key=lambda d: (len(str(d.get("ticker"))), str(d.get("ticker"))))
            return _listing(best, with_ticker=True)
    reference = next((d for d in listings if d.get("exchCode") == COMPOSITE), listings[0])
    return _listing(reference, with_ticker=False)
