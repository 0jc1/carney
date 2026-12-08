from __future__ import annotations

import pytest

from carney.sources.identifiers.cusip import (
    INVALID,
    MISSING,
    REPAIRED,
    check_digit,
    is_valid,
    normalize,
)


@pytest.mark.parametrize(
    "cusip",
    [
        "037833100",  # Apple
        "084670702",  # Berkshire Hathaway class B
        "G1151C101",  # Accenture (CINS, foreign issuer)
        "Y48125101",  # KNOT Offshore Partners
        "00370M103",  # Abivax ADS
        "46138G508",
    ],
)
def test_valid_cusips_pass_unchanged(cusip: str) -> None:
    assert is_valid(cusip)
    assert normalize(cusip) == (cusip, None)


def test_check_digit() -> None:
    assert check_digit("03783310") == "0"
    assert check_digit("08467070") == "2"
    assert check_digit("0378331") is None
    assert check_digit("0378331!") is None


@pytest.mark.parametrize(
    ("filed", "expected"),
    [
        ("37833100", "037833100"),  # spreadsheet dropped the leading zero
        ("2824100", "002824100"),  # ... two of them (Abbott)
        ("03783310", "037833100"),  # check digit missing
        ("g1151c101", "G1151C101"),  # lower case
        (" 037833100 ", "037833100"),
        ("037-833-100", "037833100"),
    ],
)
def test_repairs(filed: str, expected: str) -> None:
    assert normalize(filed) == (expected, REPAIRED if filed.strip() != expected else None)


@pytest.mark.parametrize("filed", ["037833109", "12345", "000000000", "ABCDEFGHIJ"])
def test_unfixable_values_are_kept_but_flagged(filed: str) -> None:
    cusip, flag = normalize(filed)
    assert flag == INVALID
    assert cusip == filed


@pytest.mark.parametrize("filed", [None, "", "   ", "--"])
def test_missing(filed: str | None) -> None:
    assert normalize(filed) == (None, MISSING)
