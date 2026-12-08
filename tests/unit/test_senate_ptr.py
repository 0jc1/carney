"""Senate eFD pages read offline, from hand-made fixtures (CG-2; see the fixtures' README)."""

from __future__ import annotations

from datetime import date

import pytest

from carney.sources.congress.senate.efd import (
    PAPER,
    SenateFormatError,
    SenateUnavailableError,
    csrf_token,
    office_names,
    parse_search,
)
from carney.sources.congress.senate.html import (
    SenateParseError,
    paper_pages,
    parse_senate_ptr,
)
from tests.support import CONGRESS_FIXTURES

SENATE = CONGRESS_FIXTURES / "senate"


def page(name: str) -> bytes:
    return (SENATE / name).read_bytes()


def test_the_terms_form() -> None:
    assert csrf_token(page("home.html")) == "form-token-123"
    # A challenge (or a redesign) is not worked around.
    with pytest.raises(SenateUnavailableError):
        csrf_token(page("challenge.html"))


def test_search_results() -> None:
    total, listed = parse_search(page("search_2026.json"))
    assert total == 3
    first, amended, scan = listed
    assert (first.doc_id, first.kind, first.name, first.received) == (
        "7a3f1c2e1b2c4d5e8f901234567890ab",
        "electronic",
        "Tommy Tuberville",
        date(2026, 11, 24),
    )
    assert first.url == (
        "https://efdsearch.senate.gov/search/view/ptr/7a3f1c2e-1b2c-4d5e-8f90-1234567890ab/"
    )
    assert amended.received == date(2026, 11, 30)
    assert (scan.kind, scan.last_name) == (PAPER, "Doe")
    assert office_names(first.office) == ("Tuberville", "Tommy")


@pytest.mark.parametrize(
    "content",
    [b"<html>terms</html>", b'{"data": []}', b'{"recordsFiltered": 1, "data": [["a", "b"]]}'],
)
def test_bad_search_answers(content: bytes) -> None:
    with pytest.raises(SenateFormatError):
        parse_search(content)


def test_electronic_report() -> None:
    report = parse_senate_ptr(page("ptr_tuberville.html"))
    assert (report.filed_on, report.amendment) == (date(2026, 11, 24), False)
    assert report.filer.startswith("The Honorable Tommy Tuberville")
    rows = report.rows
    assert [(r.row_no, r.owner, r.stated_ticker, r.asset_class, r.txn_type) for r in rows] == [
        (1, "self", "MSFT", "stock", "purchase"),
        (2, "spouse", "BRK-B", "stock", "partial_sale"),
        (3, "joint", "NVDA", "option", "purchase"),
        (4, "dependent", None, "government", "sale"),
        (5, "self", None, "crypto", "exchange"),
    ]
    assert (rows[0].txn_date, rows[0].amount_low, rows[0].amount_high) == (
        date(2026, 11, 3),
        15_001,
        50_000,
    )
    assert rows[2].asset_text.startswith("NVIDIA Corporation Option Type: Call")
    assert rows[2].comment == "Purchased 10 call contracts"
    assert rows[0].comment is None
    assert (rows[4].amount_low, rows[4].amount_high) == (50_000_001, None)
    assert {r.filing_status for r in rows} == {"new"}


def test_amended_report() -> None:
    report = parse_senate_ptr(page("ptr_amendment.html"))
    assert report.amendment
    assert [(r.filing_status, r.txn_type, r.amount_low) for r in report.rows] == [
        ("amended", "sale", 50_001)
    ]


def test_scans_count_their_pages() -> None:
    assert paper_pages(page("paper_scan.html")) == 2


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html><h1>Annual Report</h1></html>",
        b"<html><h1>Periodic Transaction Report</h1><table></table></html>",
        page("ptr_tuberville.html").replace(b"<td>Self</td>", b"<td>Cousin</td>", 1),
        page("ptr_tuberville.html").replace(b"$15,001 - $50,000", b"lots", 1),
    ],
)
def test_unreadable_reports(content: bytes) -> None:
    with pytest.raises(SenateParseError):
        parse_senate_ptr(content)
