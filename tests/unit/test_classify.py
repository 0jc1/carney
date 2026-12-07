from __future__ import annotations

from decimal import Decimal

import pytest

from carney.sources.sec.ownership import classify as c
from carney.sources.sec.ownership.model import OwnershipRow
from tests.support import make_filing


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("P", c.OPEN_MARKET_BUY),
        ("S", c.OPEN_MARKET_SELL),
        ("A", c.GRANT_AWARD),
        ("M", c.OPTION_EXERCISE),
        ("X", c.OPTION_EXERCISE),
        ("O", c.OPTION_EXERCISE),
        ("F", c.TAX_WITHHOLDING),
        ("G", c.GIFT),
        ("C", c.CONVERSION),
        ("J", c.OTHER),
        ("W", c.OTHER),
        ("p", c.OPEN_MARKET_BUY),
        (" S ", c.OPEN_MARKET_SELL),
        ("", c.OTHER),
        (None, c.OTHER),
    ],
)
def test_trade_type_from_code(code: str | None, expected: str) -> None:
    assert c.trade_type_for(code) == expected


def test_contradictory_direction_is_other() -> None:
    assert c.trade_type_for("P", "A") == c.OPEN_MARKET_BUY
    assert c.trade_type_for("P", "D") == c.OTHER
    assert c.trade_type_for("S", "D") == c.OPEN_MARKET_SELL
    assert c.trade_type_for("S", "A") == c.OTHER
    # Derivative positions (e.g. closing written options) can legitimately go either way.
    assert c.trade_type_for("P", "D", derivative=True) == c.OPEN_MARKET_BUY
    # Other codes don't imply a direction.
    assert c.trade_type_for("G", "A") == c.GIFT


@pytest.mark.parametrize(
    "text",
    [
        "The sales were effected pursuant to a Rule 10b5-1 trading plan adopted on May 1, 2024.",
        "Sold under a 10b5–1 plan.",  # en dash
        "Pursuant to a 10b-5-1 plan",
        "Rule 10b5 1 plan",
        "pursuant to Rule 10B5-1(c)",
    ],
)
def test_mentions_plan(text: str) -> None:
    assert c.mentions_plan(text)


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "Weighted average price.",
        "This transaction was not made pursuant to a Rule 10b5-1 trading plan.",
        "Shares were not sold under any Rule 10b5-1 plan",
        "Rule 10b-5 prohibits fraud.",
        "Rule 10b5-12 is not a thing.",
    ],
)
def test_does_not_mention_plan(text: str | None) -> None:
    assert not c.mentions_plan(text)


def test_values_only_for_priced_non_derivative_transactions() -> None:
    f = make_filing("0000000000-24-000001", codes=("P", "S"), shares="3", price="1.005")
    assert [r.value for r in f.rows] == [Decimal("3.02"), Decimal("3.02")]
    free = make_filing("0000000000-24-000002", codes=("A",), price="0")
    assert free.rows[0].value is None
    f.rows.append(OwnershipRow(seq=2, is_derivative=True, is_holding=False, txn_code="M"))
    f.rows[2].shares, f.rows[2].price = Decimal(10), Decimal(5)
    c.classify(f)
    assert f.rows[2].value is None


def test_footnote_flags_only_the_rows_that_cite_it() -> None:
    f = make_filing(
        "0000000000-24-000001",
        codes=("S", "S"),
        footnotes={"F1": "Sold pursuant to a Rule 10b5-1 plan.", "F2": "Weighted average."},
        aff10b5one=True,
    )
    f.rows[0].footnote_ids = ["F1", "F2"]
    f.rows[1].footnote_ids = ["F2"]
    c.classify(f)
    assert [(r.is_10b5_1, r.plan_basis) for r in f.rows] == [(True, "footnote"), (False, None)]


def test_checkbox_flags_every_transaction_without_footnotes() -> None:
    f = make_filing("0000000000-24-000001", codes=("S", "S"), aff10b5one=True)
    f.rows.append(OwnershipRow(seq=2, is_derivative=False, is_holding=True))
    c.classify(f)
    assert [(r.is_10b5_1, r.plan_basis) for r in f.rows] == [
        (True, "checkbox"),
        (True, "checkbox"),
        (False, None),  # holdings are never flagged
    ]


def test_remarks_flag_when_nothing_else_does() -> None:
    f = make_filing("0000000000-24-000001", codes=("S",))
    f.remarks = "All sales were made under the reporting person's 10b5-1 plan."
    c.classify(f)
    assert (f.rows[0].is_10b5_1, f.rows[0].plan_basis) == (True, "remarks")
    f.remarks = "These sales were not made under a 10b5-1 plan."
    c.classify(f)
    assert (f.rows[0].is_10b5_1, f.rows[0].plan_basis) == (False, None)


def test_classify_is_idempotent() -> None:
    f = make_filing("0000000000-24-000001", codes=("S",), aff10b5one=True)
    before = [(r.trade_type, r.value, r.is_10b5_1, r.plan_basis) for r in f.rows]
    c.classify(f)
    assert [(r.trade_type, r.value, r.is_10b5_1, r.plan_basis) for r in f.rows] == before


@pytest.mark.parametrize(
    ("shares", "price", "flags"),
    [
        ("100", "10", []),
        ("25", "25", []),  # equal by coincidence: small numbers
        ("23540000", "23540000", ["price_equals_shares"]),
        ("5000000", "4873150", ["price_implausible"]),  # a dollar total in the price field
        ("1800000", "913265", ["value_implausible"]),
        ("121956256", "31.47", []),  # a real $3.8B sale
        ("10", "750000", []),  # Berkshire Hathaway class A
    ],
)
def test_price_flags(shares: str, price: str, flags: list[str]) -> None:
    f = make_filing("0000000000-24-000001", codes=("S",), shares=shares, price=price)
    [row] = f.rows
    assert row.flags == flags
    assert (row.value is None) == bool(flags)


def test_derivative_and_holding_rows_are_not_price_checked() -> None:
    f = make_filing("0000000000-24-000001", codes=("M",), shares="5000000", price="5000000")
    f.rows[0].is_derivative = True
    f.rows.append(
        OwnershipRow(seq=1, is_derivative=False, is_holding=True, shares_owned_after=Decimal(1))
    )
    c.classify(f)
    assert [r.flags for r in f.rows] == [[], []]


# --- share arithmetic (NF-R3) -------------------------------------------------------------------


def row(
    seq: int,
    acquired_disposed: str,
    shares: str,
    after: str,
    *,
    direct_indirect: str = "D",
    title: str = "Common Stock",
    derivative: bool = False,
) -> OwnershipRow:
    return OwnershipRow(
        seq=seq,
        is_derivative=derivative,
        is_holding=False,
        security_title=title,
        txn_code="P" if acquired_disposed == "A" else "S",
        acquired_disposed=acquired_disposed,
        shares=Decimal(shares),
        shares_owned_after=Decimal(after),
        direct_indirect=direct_indirect,
    )


def test_share_math_follows_each_row() -> None:
    rows = [row(0, "A", "100", "1100"), row(1, "D", "60", "1040"), row(2, "D", "40", "1000")]
    assert c.share_math_breaks(rows) == set()


def test_share_math_flags_a_row_that_does_not_follow() -> None:
    rows = [row(0, "D", "100", "900"), row(1, "D", "100", "850")]
    assert c.share_math_breaks(rows) == {1}


def test_share_math_takes_one_figure_after_several_rows() -> None:
    # Two sales reported with the holdings after both, then a third on its own.
    rows = [row(0, "D", "100", "800"), row(1, "D", "100", "800"), row(2, "D", "50", "750")]
    assert c.share_math_breaks(rows) == set()
    # A run whose total doesn't add up: 800 - 200 is not 700.
    rows = [row(0, "D", "100", "800"), row(1, "D", "100", "700"), row(2, "D", "100", "700")]
    assert c.share_math_breaks(rows) == {1, 2}


def test_share_math_tolerance_and_scope() -> None:
    # Fractional shares round: within a share is fine.
    assert c.share_math_breaks([row(0, "A", "10.4", "1010.4"), row(1, "D", "10", "1001")]) == set()
    rows = [
        row(0, "D", "100", "900"),
        row(1, "D", "100", "5000", direct_indirect="I"),  # indirect: not checked
        row(2, "D", "100", "800", title=" common  stock"),  # same security, spelled differently
        row(3, "A", "5", "1", derivative=True),  # derivatives are not checked
        row(4, "D", "10", "40", title="Preferred Stock"),  # another security: its own chain
    ]
    assert c.share_math_breaks(rows) == set()


def test_share_math_flag_keeps_the_value() -> None:
    f = make_filing("0000000000-24-000001", codes=("S", "S"), shares="100", price="10")
    f.rows[1].shares_owned_after = Decimal(850)  # 1000 - 100 is 900
    c.classify(f)
    assert [r.flags for r in f.rows] == [[], [c.FLAG_SHARE_MATH]]
    assert f.rows[1].value == Decimal("1000.00")
