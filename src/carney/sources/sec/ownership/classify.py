"""Derived fields for insider transactions: normalized trade type (F4-4), dollar value and
Rule 10b5-1 plan flags (F4-3)."""

from __future__ import annotations

import re
from decimal import Decimal

from carney.sources.sec.ownership.model import OwnershipFiling

OPEN_MARKET_BUY = "open_market_buy"
OPEN_MARKET_SELL = "open_market_sell"
GRANT_AWARD = "grant_award"
OPTION_EXERCISE = "option_exercise"
TAX_WITHHOLDING = "tax_withholding"
GIFT = "gift"
CONVERSION = "conversion"
OTHER = "other"

TRADE_TYPES = (
    OPEN_MARKET_BUY,
    OPEN_MARKET_SELL,
    GRANT_AWARD,
    OPTION_EXERCISE,
    TAX_WITHHOLDING,
    GIFT,
    CONVERSION,
    OTHER,
)

#: SEC Form 4 transaction codes → normalized trade type. Unlisted codes map to "other".
_CODE_TO_TYPE = {
    "P": OPEN_MARKET_BUY,  # open market or private purchase
    "S": OPEN_MARKET_SELL,  # open market or private sale
    "A": GRANT_AWARD,  # grant, award or other acquisition from the issuer
    "M": OPTION_EXERCISE,  # exercise or conversion of an exempt derivative
    "X": OPTION_EXERCISE,  # exercise of an in- or at-the-money derivative
    "O": OPTION_EXERCISE,  # exercise of an out-of-the-money derivative
    "F": TAX_WITHHOLDING,  # exercise price or tax paid with securities
    "G": GIFT,  # bona fide gift
    "C": CONVERSION,  # conversion of a derivative security
}

_DASH = r"[-‐-―−]?"
#: "10b5-1" (with any dash), "10b-5-1", "10b5 1"; not "10b-5" alone.
_PLAN_RE = re.compile(rf"10\s*b\s*{_DASH}\s*5\s*{_DASH}\s*1(?!\d)", re.IGNORECASE)
#: "... not made pursuant to a Rule 10b5-1 plan" (negation within the same sentence).
_NEGATED_PLAN_RE = re.compile(rf"\bnot\b[^.;]{{0,80}}10\s*b\s*{_DASH}\s*5", re.IGNORECASE)


#: Direction each open-market type must have (A = acquired, D = disposed).
_DIRECTION = {OPEN_MARKET_BUY: "A", OPEN_MARKET_SELL: "D"}


def trade_type_for(
    code: str | None, acquired_disposed: str | None = None, *, derivative: bool = False
) -> str:
    """Normalized trade type for a transaction code.

    A non-derivative purchase reported as a disposal (or a sale reported as an acquisition)
    contradicts itself; such rows are "other" so they don't count as open-market trades.
    """
    trade_type = _CODE_TO_TYPE.get((code or "").strip().upper(), OTHER)
    expected = _DIRECTION.get(trade_type)
    if expected and not derivative and acquired_disposed and acquired_disposed != expected:
        return OTHER
    return trade_type


def mentions_plan(text: str | None) -> bool:
    """True when text says a trade was made under a Rule 10b5-1 plan (and doesn't negate it)."""
    if not text or not _PLAN_RE.search(text):
        return False
    return not _NEGATED_PLAN_RE.search(text)


def classify(filing: OwnershipFiling) -> OwnershipFiling:
    """Fill ``trade_type``, ``value``, ``is_10b5_1`` and ``plan_basis`` on every row, in place.

    Plan flags come from footnotes referenced by a row when any say so; otherwise, if the
    filing-level 10b5-1 checkbox (2023+) is ticked, or the remarks mention a plan, every
    transaction in the filing is flagged, since the filing doesn't say which ones it means.
    """
    plan_footnotes = {fid for fid, text in filing.footnotes.items() if mentions_plan(text)}
    transactions = [r for r in filing.rows if not r.is_holding]

    for row in filing.rows:
        if row.is_holding:
            row.trade_type = None
            row.value = None
            continue
        row.trade_type = trade_type_for(
            row.txn_code, row.acquired_disposed, derivative=row.is_derivative
        )
        if (
            not row.is_derivative
            and row.shares is not None
            and row.price is not None
            and row.price > 0
        ):
            row.value = (row.shares * row.price).quantize(Decimal("0.01"))
        else:
            row.value = None
        row.is_10b5_1 = bool(plan_footnotes.intersection(row.footnote_ids))
        row.plan_basis = "footnote" if row.is_10b5_1 else None

    if not any(r.is_10b5_1 for r in transactions):
        basis = None
        if filing.aff10b5one:
            basis = "checkbox"
        elif mentions_plan(filing.remarks):
            basis = "remarks"
        if basis:
            for row in transactions:
                row.is_10b5_1 = True
                row.plan_basis = basis
    return filing
