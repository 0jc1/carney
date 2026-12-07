"""Derived fields for insider transactions: normalized trade type (F4-4), dollar value, Rule
10b5-1 plan flags (F4-3), and price sanity and share arithmetic flags (NF-R3)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from itertools import pairwise

from carney.sources.sec.ownership.model import OwnershipFiling, OwnershipRow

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


#: Above any price a US-listed share has traded at (Berkshire Hathaway A peaked under $800k).
MAX_PLAUSIBLE_PRICE = Decimal(1_000_000)
#: Above any single insider transaction on record.
MAX_PLAUSIBLE_VALUE = Decimal(50_000_000_000)
#: A price equal to the share count is a typing error once numbers get this large.
_SAME_NUMBER_FROM = Decimal(1000)

#: Data quality flags. A row with a price flag has no ``value``: its price can't be trusted.
FLAG_PRICE_IMPLAUSIBLE = "price_implausible"
FLAG_PRICE_EQUALS_SHARES = "price_equals_shares"
FLAG_VALUE_IMPLAUSIBLE = "value_implausible"
PRICE_FLAGS = (FLAG_PRICE_IMPLAUSIBLE, FLAG_PRICE_EQUALS_SHARES, FLAG_VALUE_IMPLAUSIBLE)
#: Warnings that leave the value alone: the holdings after a transaction don't follow from the
#: row before (``share_math_breaks``), or, set by the price checks, a price far outside the
#: day's trading range (``carney.sources.prices.ingest``).
FLAG_SHARE_MATH = "share_math"
FLAG_OFF_MARKET = "off_market"
#: Fractional shares (dividend reinvestment) leave rounding differences in reported holdings.
SHARE_MATH_TOLERANCE = Decimal(1)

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


def price_flags(shares: Decimal | None, price: Decimal | None) -> list[str]:
    """Flags for a reported price that cannot be right, judged without market data.

    Filers sometimes type the share count, or the total dollar amount, into the price field.
    """
    if shares is None or price is None or price <= 0:
        return []
    if price == shares and price >= _SAME_NUMBER_FROM:
        return [FLAG_PRICE_EQUALS_SHARES]
    if price > MAX_PLAUSIBLE_PRICE:
        return [FLAG_PRICE_IMPLAUSIBLE]
    if shares * price > MAX_PLAUSIBLE_VALUE:
        return [FLAG_VALUE_IMPLAUSIBLE]
    return []


def _title(row: OwnershipRow) -> str:
    return " ".join((row.security_title or "").lower().split())


def share_math_breaks(rows: Sequence[OwnershipRow]) -> set[int]:
    """Seqs of share transactions whose reported holdings don't follow from the rows before.

    Within a filing, the shares directly owned after a transaction should equal the holdings
    after the previous one in the same security, plus shares acquired or minus shares disposed.
    The form allows one figure after several transactions ("following reported
    transaction(s)"), so a run of rows reporting the same holdings is checked as a whole
    against the run before it. Indirect holdings are left out: several trusts or companies
    often share one row label, and their holdings can't be told apart. Rows are taken in filing
    order, which follows the trades more often than their dates do.
    """
    chains: dict[str, list[OwnershipRow]] = defaultdict(list)
    for row in rows:
        if (
            row.is_derivative
            or row.is_holding
            or row.direct_indirect != "D"
            or row.shares is None
            or row.shares_owned_after is None
            or row.acquired_disposed not in ("A", "D")
        ):
            continue
        chains[_title(row)].append(row)

    def change(row: OwnershipRow) -> Decimal:
        shares = row.shares or Decimal(0)
        return shares if row.acquired_disposed == "A" else -shares

    def after(row: OwnershipRow) -> Decimal:
        return row.shares_owned_after or Decimal(0)

    broken: set[int] = set()
    for chain in chains.values():
        runs: list[list[OwnershipRow]] = []
        for row in sorted(chain, key=lambda r: r.seq):
            if runs and after(runs[-1][-1]) == after(row):
                runs[-1].append(row)
            else:
                runs.append([row])
        for before, run in pairwise(runs):
            expected = after(before[-1]) + sum((change(r) for r in run), Decimal(0))
            if abs(after(run[0]) - expected) > SHARE_MATH_TOLERANCE:
                broken.update(r.seq for r in run)
    return broken


def classify(filing: OwnershipFiling) -> OwnershipFiling:
    """Fill ``trade_type``, ``value``, ``flags``, ``is_10b5_1`` and ``plan_basis`` on every row,
    in place.

    Plan flags come from footnotes referenced by a row when any say so; otherwise, if the
    filing-level 10b5-1 checkbox (2023+) is ticked, or the remarks mention a plan, every
    transaction in the filing is flagged, since the filing doesn't say which ones it means.
    """
    plan_footnotes = {fid for fid, text in filing.footnotes.items() if mentions_plan(text)}
    transactions = [r for r in filing.rows if not r.is_holding]
    share_math = share_math_breaks(filing.rows)

    for row in filing.rows:
        if row.is_holding:
            row.trade_type = None
            row.value = None
            row.flags = []
            continue
        row.trade_type = trade_type_for(
            row.txn_code, row.acquired_disposed, derivative=row.is_derivative
        )
        bad_price = [] if row.is_derivative else price_flags(row.shares, row.price)
        row.flags = bad_price + ([FLAG_SHARE_MATH] if row.seq in share_math else [])
        if (
            not row.is_derivative
            and not bad_price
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
