"""What a Congress report says was traded: the ticker it states, and the kind of asset.

The House gives asset type codes in brackets ("Apple Inc. (AAPL) [ST]"); the Senate spells them
out ("Stock", "Stock Option"). Both become one ``asset_class``. Only stocks, funds and options
on them can be linked to a priced security (S-31).
"""

from __future__ import annotations

import re

STOCK = "stock"
ETF = "etf"
OPTION = "option"
FUND = "fund"
BOND = "bond"
GOVERNMENT = "government"
CRYPTO = "crypto"
OTHER = "other"
ASSET_CLASSES = (STOCK, ETF, OPTION, FUND, BOND, GOVERNMENT, CRYPTO, OTHER)

#: House asset type codes (https://fd.house.gov/reference/asset-type-codes.aspx).
HOUSE_CODES = {
    "ST": STOCK,  # stocks (including ADRs)
    "EF": ETF,  # exchange-traded funds
    "OP": OPTION,  # stock options
    "SA": STOCK,  # stock appreciation rights
    "MF": FUND,  # mutual funds
    "PS": OTHER,  # stock that is not publicly traded
    "CS": BOND,  # corporate securities (bonds and notes)
    "GS": GOVERNMENT,  # government securities and agency debt
    "CT": CRYPTO,  # cryptocurrency
    "OT": OTHER,  # other
}
#: Senate asset types, as the eFD spells them.
SENATE_TYPES = {
    "stock": STOCK,
    "stock option": OPTION,
    "corporate bond": BOND,
    "municipal security": GOVERNMENT,
    "government security": GOVERNMENT,
    "mutual fund": FUND,
    "exchange traded fund": ETF,
    "etf": ETF,
    "cryptocurrency": CRYPTO,
    "other securities": OTHER,
    "non-public stock": OTHER,
}

_TICKER = re.compile(r"^[A-Z][A-Z0-9]{0,6}(?:-[A-Z0-9]{1,3})?$")
_PAREN = re.compile(r"\(([A-Za-z0-9.\-/ ]{1,12})\)")
_EXCHANGE = re.compile(
    r"\b(?:TICKER|Ticker|NYSE ?ARCA|NYSEARCA|NYSE ?AMERICAN|NYSEAMERICAN|NYSE|NASDAQ|NASDAQGS|NASDAQGM|"
    r"NASDAQCM|BATS|CBOE|AMEX|OTC|OTCMKTS)\s*:\s*([A-Za-z0-9.\-/]{1,10})\b"
)


def clean_ticker(raw: str | None) -> str | None:
    """A stated ticker in SEC style ("BRK.B", "BRK/B" and "BRK B" give BRK-B), or None when it
    doesn't look like one."""
    if not raw:
        return None
    symbol = re.sub(r"[./ ]", "-", raw.strip().upper()).strip("-")
    return symbol if _TICKER.match(symbol) else None


def stated_ticker(asset_text: str) -> str | None:
    """The ticker a report states for an asset: "Apple Inc. (AAPL)", "... NYSEARCA: DIA". The
    last one wins (the asset name can hold parentheses of its own)."""
    exchange = _EXCHANGE.findall(asset_text)
    if exchange:
        found = clean_ticker(exchange[-1])
        if found:
            return found
    for raw in reversed(_PAREN.findall(asset_text)):
        found = clean_ticker(raw)
        if found:
            return found
    return None


def house_class(code: str | None) -> str:
    return HOUSE_CODES.get((code or "").upper(), OTHER)


def senate_class(asset_type: str | None) -> str:
    return SENATE_TYPES.get(" ".join((asset_type or "").lower().split()), OTHER)


def asset_key(ticker: str | None, asset_text: str) -> str:
    """What identifies an asset for mapping (S-31): its stated ticker, else its name."""
    if ticker:
        return f"T:{ticker}"
    name = re.sub(r"\s+", " ", re.sub(r"\[[A-Z]{2}\]", "", asset_text)).strip().upper()
    return f"N:{name[:200]}"
