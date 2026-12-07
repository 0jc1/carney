"""Company names compared across sources: 13F filings ("INTL BUSINESS MACHS"), OpenFIGI
("INTL BUSINESS MACHINES CORP"), SEC's ticker list ("INTERNATIONAL BUSINESS MACHINES CORP").

Two checks:

- ``names_agree``: loose, for confirming that a ticker found for a CUSIP still belongs to the same
  company (a ticker can be reused by another one). The first words must match, allowing for the
  abbreviations 13F filers use.
- ``name_key``: strict, for the name-match fallback: names with the same key are taken to be the
  same company.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

#: Legal forms and filler that say nothing about which company it is.
_NOISE = frozenset(
    """
    INC INCORPORATED CORP CORPORATION CO COMPANY COS LTD LIMITED PLC LLC LP L P NV N V SA S A AG SE
    THE DEL DE NEW HLDGS HLDG HOLDINGS HOLDING GROUP GRP TR TRUST ETF FD FUND CL CLASS COM
    SHS SH ORD ADR ADS SPONSORED SPON UNIT UNITS
    """.split()  # noqa: SIM905
)
#: Abbreviations common in 13F names, expanded so both spellings compare equal.
_ABBREVIATIONS = {
    "INTL": "INTERNATIONAL",
    "INTERNATL": "INTERNATIONAL",
    "MACHS": "MACHINES",
    "SYS": "SYSTEMS",
    "TECHNOLOGIES": "TECHNOLOGY",
    "TECH": "TECHNOLOGY",
    "TECHS": "TECHNOLOGY",
    "PPTYS": "PROPERTIES",
    "RLTY": "REALTY",
    "FINL": "FINANCIAL",
    "SVCS": "SERVICES",
    "SVC": "SERVICES",
    "MGMT": "MANAGEMENT",
    "PHARMACEUTICALS": "PHARMACEUTICAL",
    "PHARMA": "PHARMACEUTICAL",
    "AMER": "AMERICA",
    "AMERN": "AMERICAN",
    "NATL": "NATIONAL",
    "INDS": "INDUSTRIES",
    "RES": "RESOURCES",
    "COMMUNICATIONS": "COMMUNICATION",
    "COMMUNICATNS": "COMMUNICATION",
    "COMM": "COMMUNICATION",
    "LABS": "LABORATORIES",
    "ENTMT": "ENTERTAINMENT",
    "PETE": "PETROLEUM",
    "MTRS": "MOTORS",
    "BK": "BANK",
    "BANCORPORATION": "BANCORP",
    "MED": "MEDICAL",
    "ELEC": "ELECTRIC",
    "SOLUTIONS": "SOLUTION",
    "SCIENCES": "SCIENCE",
    "THERAPEUTICS": "THERAPEUTIC",
    "PARTNERS": "PARTNER",
    "INVTS": "INVESTMENTS",
    "INVT": "INVESTMENT",
    "CAP": "CAPITAL",
    "MFG": "MANUFACTURING",
    "HEALTHCARE": "HEALTH CARE",
}
_NON_WORD = re.compile(r"[^A-Z0-9]+")


@lru_cache(maxsize=1 << 16)
def words(name: str | None) -> tuple[str, ...]:
    """The words of a name that identify the company, abbreviations expanded."""
    if not name:
        return ()
    text = name.upper().replace("&", " AND ").replace("'", "")
    found: list[str] = []
    for raw in _NON_WORD.split(text):
        if not raw:
            continue
        for word in _ABBREVIATIONS.get(raw, raw).split():
            if word not in _NOISE and word != "AND":
                found.append(word)
    # "AT&T" leaves "AT", "T"; a name made only of noise ("TRUST CO") keeps its words.
    return tuple(found) or tuple(w for w in _NON_WORD.split(text) if w)


def name_key(name: str | None) -> str:
    """Names with the same key are taken to be the same company."""
    return " ".join(words(name))


def _same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    if len(short) < 3 or short[0] != long[0]:
        return False
    if long.startswith(short):
        return True
    # An abbreviation keeps the word's letters in order: MACHS, MACHINES.
    letters = iter(long)
    return all(letter in letters for letter in short)


def names_agree(a: str | None, b: str | None) -> bool:
    """Whether two names plausibly belong to the same company: their first words match."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return False
    if not _same_word(wa[0], wb[0]):
        return False
    # One-letter or very short first words ("AT", "3M") need the second word too, when both
    # names have one.
    if len(wa[0]) < 3 and len(wa) > 1 and len(wb) > 1:
        return _same_word(wa[1], wb[1])
    return True


def any_agree(name: str | None, others: Iterable[str | None]) -> bool:
    return any(names_agree(name, other) for other in others if other)
