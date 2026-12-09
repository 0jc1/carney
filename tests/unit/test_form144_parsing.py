"""Form 144 notices from real EDGAR submissions (144-1). Expected values were checked by hand
against each notice."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from carney.sources.sec.form144.matching import name_key, names_match
from carney.sources.sec.form144.parser import Form144ParseError, parse_form144_submission
from tests.support import form144_accessions, form144_submission

# accession: (form, filed, issuer CIK, seller CIK, seller, relationships, shares, value,
#             approximate sale date, previous accession)
EXPECTED = {
    "0001379160-26-000049": (
        "144",
        date(2026, 11, 17),
        "0001053706",
        "0001379160",
        "Paul A. Maleh",
        ["Officer", "Director"],
        "7500",
        "1544271.75",
        date(2026, 11, 17),
        None,
    ),
    "0001628280-26-074457": (
        "144/A",
        date(2026, 11, 17),
        "0000101538",
        "0001398052",
        "Richard Isaak",
        ["Former CFO"],
        "187169",
        "578352.21",
        date(2026, 11, 16),
        "0001628280-26-074235",
    ),
    "0001628280-26-074583": (
        "144",
        date(2026, 11, 17),
        "0000101984",
        "0001216546",
        "Satjiv Chahil",
        ["Director"],
        "125000",
        "750000",
        date(2026, 11, 17),
        None,
    ),
    "0001950047-23-001587": (
        "144",
        date(2023, 6, 14),
        "0001003935",
        "0001966098",
        "CRAIG COSTIGAN",
        ["Officer"],
        "1232",
        "280896.00",
        date(2023, 6, 14),
        None,
    ),
    "0001950047-26-011200": (
        "144",
        date(2026, 11, 17),
        "0001031308",
        "0002062214",
        "JULIEN MOUTTE",
        ["Officer"],
        "6000",
        "261964.20",
        date(2026, 11, 17),
        None,
    ),
    "0001957799-23-000104": (
        "144",
        date(2023, 6, 14),
        "0001013857",
        "0001032235",
        "TREFLER ALAN",
        ["Member of immediate family of any of the foregoing"],
        "10000",
        "502763.32",
        date(2023, 6, 14),
        None,
    ),
    "0001961665-23-000012": (
        "144/A",
        date(2023, 6, 14),
        "0001026655",
        "0001753920",
        "PALOMAKI ERIC",
        ["Officer"],
        "5000",
        "100000.00",
        date(2023, 6, 14),
        "0001961665-23-000011",
    ),
    "0001976408-26-000945": (
        "144",
        date(2026, 11, 17),
        "0001016838",
        "0002046196",
        "Sami Totah",
        ["Director"],
        "2899",
        "31889.00",
        date(2026, 11, 16),
        None,
    ),
}


def test_every_fixture_has_expected_values() -> None:
    assert sorted(EXPECTED) == form144_accessions()


@pytest.mark.parametrize("accession", sorted(EXPECTED))
def test_parses_notice(accession: str) -> None:
    form, filed, issuer, seller_cik, seller, rels, shares, value, sale, previous = EXPECTED[
        accession
    ]
    n = parse_form144_submission(form144_submission(accession))
    assert n.accession == accession
    assert n.form_type == form
    assert n.filed_date == filed
    assert n.accepted_at is not None
    assert n.issuer_cik == issuer
    assert n.seller_cik == seller_cik
    assert n.seller_name == seller
    assert n.relationships == rels
    assert n.shares == Decimal(shares)
    assert n.value == Decimal(value)
    assert n.approx_sale_date == sale
    assert n.previous_accession == previous
    assert n.amendment == form.endswith("/A")
    assert len(n.lines) == 1
    assert n.lines[0].broker


def test_reads_plan_adoption_and_past_sales() -> None:
    n = parse_form144_submission(form144_submission("0001379160-26-000049"))
    assert n.plan_adoption_dates == [date(2025, 11, 19)]
    assert len(n.sold_past_3_months) == 1
    assert n.lines[0].broker == "Robert W. Baird"
    assert n.notice_date == date(2026, 11, 17)


def test_rejects_other_forms() -> None:
    raw = form144_submission("0001379160-26-000049").replace(
        b"CONFORMED SUBMISSION TYPE:\t144", b"CONFORMED SUBMISSION TYPE:\t4", 1
    )
    with pytest.raises(Form144ParseError, match="not a Form 144"):
        parse_form144_submission(raw)


def test_rejects_notice_without_xml() -> None:
    raw = form144_submission("0001379160-26-000049")
    head = raw.split(b"<DOCUMENT>", 1)[0]
    with pytest.raises(Form144ParseError):
        parse_form144_submission(head)


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Satjiv Chahil", "CHAHIL SATJIV S", True),
        ("Paul A. Maleh", "MALEH PAUL A", True),
        ("Robert Smith Jr.", "SMITH ROBERT", True),
        ("Robert Smith", "SMITH JOHN", False),
        ("Smith", "SMITH ROBERT", False),
        (None, "SMITH ROBERT", False),
    ],
)
def test_names_match(a: str | None, b: str, same: bool) -> None:
    assert names_match(a, b) is same


def test_name_key_drops_initials_and_suffixes() -> None:
    assert name_key("Robert J. Smith III") == frozenset({"ROBERT", "SMITH"})
