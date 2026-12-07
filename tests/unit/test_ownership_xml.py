from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from carney.sources.sec.ownership.model import OWNERSHIP_FORMS
from carney.sources.sec.ownership.xml_parser import (
    OwnershipParseError,
    parse_ownership_submission,
    parse_ownership_xml,
)
from tests.support import submission, submission_accessions


@pytest.mark.parametrize("accession", submission_accessions())
def test_every_fixture_parses(accession: str) -> None:
    filing = parse_ownership_submission(submission(accession))
    assert filing.accession == accession
    assert filing.form_type in OWNERSHIP_FORMS
    assert filing.filed_date == date(2024, 11, 15)
    assert filing.accepted_at is not None
    assert filing.owners
    assert [r.seq for r in filing.rows] == list(range(len(filing.rows)))
    for row in filing.rows:
        assert (row.trade_type is None) == row.is_holding
        assert set(row.footnote_ids) <= set(filing.footnotes)


def test_form4_with_plan_sales_and_option_exercise() -> None:
    f = parse_ownership_submission(submission("0000950170-24-127503"))
    assert (f.form_type, f.issuer_cik, f.issuer_name, f.issuer_ticker) == (
        "4",
        "0000108312",
        "Woodward, Inc.",
        "WWD",
    )
    assert f.period_of_report == date(2024, 11, 14)
    assert f.accepted_at is not None
    assert f.accepted_at.astimezone(UTC) == datetime(2024, 11, 15, 19, 8, 49, tzinfo=UTC)
    assert (f.issuer_sic, f.issuer_sic_description) == ("3620", "ELECTRICAL INDUSTRIAL APPARATUS")
    assert f.aff10b5one is True
    assert f.schema_version == "X0508"
    [owner] = f.owners
    assert (owner.cik, owner.name, owner.is_officer, owner.officer_title) == (
        "0001454930",
        "Cromwell Thomas G",
        True,
        "EVP and COO",
    )
    assert not owner.is_director

    exercise, sale1, sale2, holding, option = f.rows
    assert exercise.txn_code == "M"
    assert exercise.trade_type == "option_exercise"
    assert exercise.acquired_disposed == "A"
    # The plan footnote is attached to the sales only.
    assert not exercise.is_10b5_1
    assert sale1.trade_type == "open_market_sell"
    assert (sale1.shares, sale1.price, sale1.value) == (
        Decimal(6193),
        Decimal("174.96"),
        Decimal("1083527.28"),
    )
    assert sale1.shares_owned_after == Decimal(13231)
    assert sale1.footnote_ids == ["F1", "F2"]
    assert (sale1.is_10b5_1, sale1.plan_basis) == (True, "footnote")
    assert (sale2.is_10b5_1, sale2.plan_basis) == (True, "footnote")
    assert holding.is_holding
    assert (holding.direct_indirect, holding.shares_owned_after) == ("I", Decimal(388))
    assert option.is_derivative
    assert option.trade_type == "option_exercise"
    assert option.value is None  # derivative rows carry no dollar value
    assert option.conversion_price == Decimal("104.77")
    assert (option.exercise_date, option.expiration_date) == (date(2020, 10, 1), date(2029, 10, 1))
    assert (option.underlying_title, option.underlying_shares) == (
        "Woodward, Inc. Common Stock",
        Decimal(7913),
    )
    assert "Rule 10b5-1" in f.footnotes["F1"]


def test_two_reporting_owners() -> None:
    f = parse_ownership_submission(submission("0001104659-24-119724"))
    assert [o.cik for o in f.owners] == ["0001607203", "0001836609"]
    assert all(o.is_ten_percent_owner and not o.is_officer for o in f.owners)
    assert [r.security_title for r in f.rows if not r.is_holding] == [
        "7.875% Series D Preferred Stock",
        "8.625% Series C Preferred Stock",
        "7.875% Series D Preferred Stock",
    ]
    assert all(r.direct_indirect == "I" for r in f.rows)
    # Quotes and whitespace in footnotes survive, collapsed to single spaces.
    assert '"indirect pecuniary interest"' in f.footnotes["F2"]
    assert "  " not in f.footnotes["F2"]


def test_form3_reports_holdings_only() -> None:
    f = parse_ownership_submission(submission("0001213900-24-098716"))
    assert f.form_type == "3"
    assert len(f.owners) == 2
    assert all(r.is_holding for r in f.rows)
    assert all(r.trade_type is None and not r.is_10b5_1 for r in f.rows)
    warrant = f.rows[3]
    assert warrant.is_derivative
    assert warrant.security_title == "Warrants (right to buy)"
    assert warrant.conversion_price == Decimal("2.11")
    assert (warrant.exercise_date, warrant.expiration_date) == (
        date(2023, 2, 28),
        date(2028, 2, 28),
    )
    assert warrant.underlying_shares == Decimal(15385)
    assert f.issuer_sic == "0700"  # leading zero kept


def test_amendment_fields() -> None:
    f = parse_ownership_submission(submission("0001683168-24-008168"))
    assert f.form_type == "4/A"
    assert f.is_amendment
    assert f.base_form == "4"
    assert f.date_of_orig_sub == date(2024, 11, 7)
    [row] = f.rows
    assert row.trade_type == "open_market_buy"
    assert row.value == Decimal("4828.68")


def test_purchase_reported_as_disposal_is_other() -> None:
    """Form 5 row coded P (purchase) but marked D (disposed): contradictory, so not a buy."""
    f = parse_ownership_submission(submission("0001718133-24-000004"))
    coded_p = [r for r in f.rows if r.txn_code == "P"]
    assert len(coded_p) == 1
    assert coded_p[0].acquired_disposed == "D"
    assert coded_p[0].trade_type == "other"
    assert coded_p[0].value is None  # price 0


def test_fractional_shares_and_missing_holdings() -> None:
    f = parse_ownership_submission(submission("0001953807-24-000001"))
    [row] = f.rows
    assert row.shares == Decimal("2475.248")
    assert row.shares_owned_after is None
    assert row.value == Decimal("25000.00")
    assert f.footnotes == {}


def _doc(body: str, *, root: str = "ownershipDocument", form: str = "4") -> bytes:
    form_el = f"<documentType>{form}</documentType>" if form else ""
    return f"<?xml version='1.0'?><{root}>{form_el}{body}</{root}>".encode()


_ISSUER = "<issuer><issuerCik>123</issuerCik><issuerName>X</issuerName></issuer>"
_OWNER = (
    "<reportingOwner><reportingOwnerId><rptOwnerCik>456</rptOwnerCik>"
    "<rptOwnerName>Y</rptOwnerName></reportingOwnerId></reportingOwner>"
)


def test_minimal_document_and_value_wrappers() -> None:
    body = (
        _ISSUER.replace("</issuer>", "<issuerTradingSymbol>none</issuerTradingSymbol></issuer>")
        + _OWNER
        + "<nonDerivativeTable><nonDerivativeTransaction>"
        "<securityTitle><value>Common</value></securityTitle>"
        "<transactionDate><value>2024-01-02-05:00</value></transactionDate>"
        "<transactionCoding><transactionCode>p</transactionCode></transactionCoding>"
        "<transactionAmounts><transactionShares><value>1,000</value></transactionShares>"
        "<transactionPricePerShare><value>$2.50</value><footnoteId id='F1'/>"
        "</transactionPricePerShare>"
        "<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>"
        "</transactionAmounts></nonDerivativeTransaction></nonDerivativeTable>"
        "<footnotes><footnote id='F1'>Weighted\n   average.</footnote></footnotes>"
    )
    f = parse_ownership_xml(_doc(body), accession="0000000000-24-000001")
    assert f.issuer_cik == "0000000123"
    assert f.issuer_ticker is None
    assert f.owners[0].cik == "0000000456"
    [row] = f.rows
    assert (row.txn_date, row.txn_code, row.trade_type) == (
        date(2024, 1, 2),
        "P",
        "open_market_buy",
    )
    assert (row.shares, row.price, row.value) == (
        Decimal(1000),
        Decimal("2.50"),
        Decimal("2500.00"),
    )
    assert f.footnotes == {"F1": "Weighted average."}
    assert f.filed_date is None  # comes from the submission header


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (_doc(_ISSUER + _OWNER, root="edgarSubmission"), "not <ownershipDocument>"),
        (_doc(_ISSUER + _OWNER, form=""), "documentType"),
        (_doc(_OWNER), "issuerCik"),
        (_doc(_ISSUER), "no reporting owner"),
        (_doc(_ISSUER + "<reportingOwner><reportingOwnerId/></reportingOwner>"), "without CIK"),
    ],
)
def test_invalid_documents(xml: bytes, message: str) -> None:
    with pytest.raises(OwnershipParseError, match=message):
        parse_ownership_xml(xml, accession="0000000000-24-000001")


def test_submission_without_ownership_xml() -> None:
    raw = (
        b"<SEC-HEADER>\nACCESSION NUMBER: 0000000000-24-000001\n</SEC-HEADER>\n"
        b"<DOCUMENT>\n<TYPE>4\n<TEXT>\nplain text\n</TEXT>\n</DOCUMENT>"
    )
    with pytest.raises(OwnershipParseError, match="no ownership XML"):
        parse_ownership_submission(raw)
    with pytest.raises(OwnershipParseError, match="no accession"):
        parse_ownership_submission(b"<DOCUMENT><TEXT><XML><ownershipDocument/></XML></TEXT>")
