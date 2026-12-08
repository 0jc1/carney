"""CUSIP validation and repair for identifiers as filed in 13F information tables.

A CUSIP is 9 characters: a 6-character issuer number, a 2-character issue number and a check
digit. Filers' spreadsheets lose leading zeros (``37833100`` for Apple's ``037833100``) and
sometimes drop the check digit; both are repaired when the check digit confirms the fix.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

_ALLOWED_RE = re.compile(r"[^0-9A-Z*@#]")
_VALUES = {
    **{str(d): d for d in range(10)},
    **{chr(ord("A") + i): 10 + i for i in range(26)},
    "*": 36,
    "@": 37,
    "#": 38,
}

#: Row flags set by ``normalize``.
REPAIRED, INVALID, MISSING = "cusip_repaired", "cusip_invalid", "cusip_missing"


class Normalized(NamedTuple):
    #: The CUSIP to store and group by: valid, repaired, or (flagged invalid) as filed.
    cusip: str | None
    #: Flag for the row, or None when the filed value was a valid CUSIP.
    flag: str | None


def check_digit(base: str) -> str | None:
    """The check digit for the first 8 characters of a CUSIP, or None if they can't be one."""
    if len(base) != 8:
        return None
    total = 0
    for i, ch in enumerate(base):
        value = _VALUES.get(ch)
        if value is None:
            return None
        if i % 2 == 1:
            value *= 2
        total += value // 10 + value % 10
    return str((10 - total % 10) % 10)


def is_valid(cusip: str) -> bool:
    return len(cusip) == 9 and check_digit(cusip[:8]) == cusip[8]


@lru_cache(maxsize=1 << 18)
def normalize(value: str | None) -> Normalized:
    """Validate a CUSIP as filed, repairing lost leading zeros or a missing check digit.

    Cached: a quarter of 13F rows has millions of rows but only tens of thousands of CUSIPs.
    """
    cleaned = _ALLOWED_RE.sub("", (value or "").upper())
    if not cleaned:
        return Normalized(None, MISSING)
    if not cleaned.strip("0"):
        # Placeholder zeros pass the check digit but identify nothing.
        return Normalized(cleaned, INVALID)
    if is_valid(cleaned):
        return Normalized(cleaned, None if cleaned == (value or "").strip() else REPAIRED)
    if 6 <= len(cleaned) < 9:
        padded = cleaned.rjust(9, "0")
        if is_valid(padded):
            return Normalized(padded, REPAIRED)
        if len(cleaned) == 8:
            digit = check_digit(cleaned)
            if digit is not None:
                return Normalized(cleaned + digit, REPAIRED)
    return Normalized(cleaned, INVALID)
