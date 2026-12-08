"""House PTRs read offline from real saved documents (CG-2, CG-3, NF-M2)."""

from __future__ import annotations

import io
import zipfile
from datetime import date

import pytest

from carney.sources.congress.amounts import AmountError, parse_amount
from carney.sources.congress.assets import (
    asset_key,
    clean_ticker,
    house_class,
    senate_class,
    stated_ticker,
)
from carney.sources.congress.house.index import (
    BASE_URL,
    ELECTRONIC,
    PAPER,
    IndexFormatError,
    parse_index,
)
from carney.sources.congress.house.pdf import (
    MAX_BYTES,
    PtrParseError,
    ScannedDocumentError,
    parse_house_ptr,
)
from carney.sources.congress.loader import NOTIFIED_BEFORE_TRADE, TRADE_AFTER_FILING, row_checks
from carney.sources.congress.model import TxnRow
from tests.support import CONGRESS_FIXTURES

HOUSE = CONGRESS_FIXTURES / "house"


def ptr(doc_id: str):
    return parse_house_ptr((HOUSE / f"{doc_id}.pdf").read_bytes())


# --- amounts and assets -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "low", "high"),
    [
        ("$1,001 - $15,000", 1_001, 15_000),
        ("$1,000,001 -\n$5,000,000", 1_000_001, 5_000_000),
        ("Over $50,000,000", 50_000_001, None),
        ("Spouse/DC Over $1,000,000", 1_000_001, None),
        ("$15,001 - $50,000", 15_001, 50_000),
        ("$2,500", 2_500, 2_500),
    ],
)
def test_amounts_are_ranges(text: str, low: int, high: int | None) -> None:
    amount = parse_amount(text)
    assert (amount.low, amount.high) == (low, high)
    assert "\n" not in amount.text


@pytest.mark.parametrize("text", ["", "None", "$15,000 - $1,001", "$1 - $2 - $3", "Over $1 - $2"])
def test_bad_amounts(text: str) -> None:
    with pytest.raises(AmountError):
        parse_amount(text)


@pytest.mark.parametrize(
    ("text", "ticker"),
    [
        ("Apple Inc. - Common Stock (AAPL)", "AAPL"),
        ("Berkshire Hathaway Inc. New Common Stock (BRK.B)", "BRK-B"),
        ("DIA - State Street SPDR Dow Jones Indust Avg ETF Trust NYSEARCA: DIA", "DIA"),
        ("Alphabet Inc. (Class A) (GOOGL)", "GOOGL"),
        ("Bitcoin (CRYPTO:BTC)", None),
        ("US Treasury Note 3.5% DUE 1/31/30 (91282CGJ4)", None),
        ("Invesco QQQ", None),
        ("Torch Capital III LP", None),
    ],
)
def test_stated_tickers(text: str, ticker: str | None) -> None:
    assert stated_ticker(text) == ticker


def test_ticker_cleaning_and_keys() -> None:
    assert clean_ticker("brk/b") == "BRK-B"
    assert clean_ticker("--") is None
    assert clean_ticker("TOO-LONG-TICKER") is None
    assert asset_key("AAPL", "Apple Inc. (AAPL) [ST]") == "T:AAPL"
    assert asset_key(None, "Invesco  QQQ [OT]") == "N:INVESCO QQQ"


def test_asset_classes() -> None:
    assert [house_class(c) for c in ("ST", "EF", "OP", "GS", "CT", "PS", "XX", None)] == [
        "stock", "etf", "option", "government", "crypto", "other", "other", "other",
    ]  # fmt: skip
    assert senate_class("Stock Option") == "option"
    assert senate_class("  stock ") == "stock"
    assert senate_class("Real estate") == "other"


# --- the yearly index -------------------------------------------------------------------------


def test_index_keeps_ptrs_only() -> None:
    entries = parse_index((HOUSE / "2026FD_subset.zip").read_bytes(), 2026)
    by_id = {e.doc_id: e for e in entries}
    assert set(by_id) == {"20034201", "20035821", "9116249", "20033981", "20099999"}
    alford = by_id["20034201"]
    assert (alford.name, alford.state_dst, alford.filing_date) == (
        "Hon. Mark Alford",
        "MO04",
        date(2026, 3, 31),
    )
    assert (alford.kind, by_id["9116249"].kind) == (ELECTRONIC, PAPER)
    # Scans are under ptr-pdfs too.
    assert by_id["9116249"].url == f"{BASE_URL}/ptr-pdfs/2026/9116249.pdf"


def _zip(xml: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("2026FD.xml", xml)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "content",
    [
        b"not a zip",
        _zip(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><FinancialDisclosure/>'),
        _zip(
            b"<FinancialDisclosure><Member><Last>X</Last><FilingType>P</FilingType>"
            b"<FilingDate>13/45/2026</FilingDate><DocID>20000001</DocID></Member>"
            b"</FinancialDisclosure>"
        ),
    ],
)
def test_bad_indexes_are_refused(content: bytes) -> None:
    with pytest.raises(IndexFormatError):
        parse_index(content, 2026)


# --- the PDFs ---------------------------------------------------------------------------------


def test_report_header_and_rows_across_pages() -> None:
    report = ptr("20034201")
    assert (report.doc_id, report.name, report.status, report.state_dst) == (
        "20034201",
        "Hon. Mark Alford",
        "Member",
        "MO04",
    )
    assert (report.pages, report.signed_on, len(report.rows)) == (3, date(2026, 3, 31), 9)
    first = report.rows[0]
    assert first == TxnRow(
        row_no=1,
        clerk_id=None,
        owner="self",
        asset_text="Amazon.com, Inc. - Common Stock (AMZN)",
        stated_ticker="AMZN",
        asset_type="ST",
        asset_class="stock",
        txn_type="partial_sale",
        txn_date=date(2026, 3, 16),
        notification_date=date(2026, 3, 16),
        amount_low=1_001,
        amount_high=15_000,
        amount_text="$1,001 - $15,000",
        filing_status="new",
        subholding_of="Putnam Investments",
        description=first.description,
    )
    assert first.description.startswith("The full transaction included the following sales: T")
    assert first.description.endswith("PYPL – 9.021 shares sold @ $47.735/share")
    by_asset = {r.asset_text: r for r in report.rows}
    assert by_asset["Berkshire Hathaway Inc. New Common Stock (BRK.B)"].stated_ticker == "BRK-B"
    dia = by_asset["DIA - State Street SPDR Dow Jones Indust Avg ETF Trust NYSEARCA: DIA"]
    assert (dia.stated_ticker, dia.asset_type, dia.location) == ("DIA", "OT", "US")
    assert by_asset["Invesco QQQ"].stated_ticker is None
    # The row split by the page break keeps its labels.
    assert all(r.subholding_of == "Putnam Investments" for r in report.rows)
    assert [r.row_no for r in report.rows] == list(range(1, 10))


def test_amended_report_with_the_clerks_ids() -> None:
    rows = ptr("20024923").rows
    assert [(r.clerk_id, r.filing_status) for r in rows] == [
        ("2000116760", "amended"),
        ("2000116761", "amended"),
        (None, "new"),
    ]
    assert [(r.asset_text, r.asset_class, r.txn_type) for r in rows] == [
        ("U.S. Treasury Bond", "government", "purchase")
    ] * 3
    assert [(r.txn_date, r.amount_low, r.amount_high) for r in rows] == [
        (date(2023, 11, 17), 1_001, 15_000),
        (date(2024, 2, 20), 1_001, 15_000),
        (date(2023, 11, 8), 15_001, 50_000),
    ]


def test_spouse_rows_with_an_open_ended_amount() -> None:
    rows = ptr("20025424").rows
    assert len(rows) == 7
    assert {r.owner for r in rows} == {"spouse"}
    torch = rows[2]
    assert (torch.asset_text, torch.asset_type, torch.location, torch.description) == (
        "Torch Capital III LP",
        "OT",
        "US",
        "Pooled Investment Fund",
    )
    over = rows[4]
    assert (over.amount_low, over.amount_high, over.amount_text) == (
        1_000_001,
        None,
        "Spouse/DC Over $1,000,000",
    )
    assert over.txn_type == "partial_sale"


def test_options() -> None:
    rows = ptr("20024542").rows
    assert [(r.stated_ticker, r.asset_class, r.amount_low, r.amount_high) for r in rows] == [
        ("PANW", "option", 500_001, 1_000_000),
        ("PANW", "option", 100_001, 250_000),
    ]
    assert rows[0].description == (
        "Purchased 50 call options with a strike price of $200 and an expiration date of 1/17/25."
    )


@pytest.mark.parametrize(
    ("doc_id", "owners", "types"),
    [
        ("20024403", {"dependent"}, ["purchase", "partial_sale"]),
        ("20026639", {"self"}, ["exchange", "exchange"]),
        ("20035821", {"spouse", "self"}, ["partial_sale", "purchase", "purchase"]),
    ],
)
def test_owners_and_types(doc_id: str, owners: set[str], types: list[str]) -> None:
    rows = ptr(doc_id).rows
    assert {r.owner for r in rows} == owners
    assert [r.txn_type for r in rows] == types


def test_joint_rows() -> None:
    assert "joint" in {r.owner for r in ptr("20024606").rows}


def test_crypto_has_no_ticker() -> None:
    rows = ptr("20033981").rows
    btc = rows[0]
    assert (btc.asset_text, btc.stated_ticker, btc.asset_class, btc.owner) == (
        "Bitcoin (CRYPTO:BTC)",
        None,
        "crypto",
        "spouse",
    )
    assert rows[1].subholding_of == "Moran Wealth IRA"


def test_scanned_reports_have_no_text_layer() -> None:
    with pytest.raises(ScannedDocumentError) as found:
        ptr("9116249")
    assert found.value.pages == 1


@pytest.mark.parametrize("content", [b"%PDF-1.4 garbage", b"", b"<html>not found</html>"])
def test_unreadable_documents(content: bytes) -> None:
    with pytest.raises(PtrParseError):
        parse_house_ptr(content)


def test_oversized_documents_are_refused() -> None:
    with pytest.raises(PtrParseError, match="allowed"):
        parse_house_ptr(b"%PDF" + b"0" * MAX_BYTES)


# --- lag and checks ---------------------------------------------------------------------------


def _row(txn: date, notified: date | None = None) -> TxnRow:
    return TxnRow(1, None, "self", "X (X)", "X", "ST", "stock", "purchase", txn, notified, 1, 2, "")


def test_reporting_lag_and_late_filings() -> None:
    filed = date(2026, 3, 31)
    assert row_checks(_row(date(2026, 3, 16)), filed, 45) == (15, False, [])
    assert row_checks(_row(date(2026, 2, 14)), filed, 45) == (45, False, [])
    assert row_checks(_row(date(2026, 2, 13)), filed, 45) == (46, True, [])
    assert row_checks(_row(date(2026, 4, 2)), filed, 45) == (-2, False, [TRADE_AFTER_FILING])
    assert row_checks(_row(date(2026, 3, 16), date(2026, 3, 10)), filed, 45)[2] == [
        NOTIFIED_BEFORE_TRADE
    ]
