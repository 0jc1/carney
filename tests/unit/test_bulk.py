from __future__ import annotations

import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from carney.sources.sec.ownership import bulk
from carney.sources.sec.ownership.model import OwnershipFiling, OwnershipRow
from carney.sources.sec.ownership.xml_parser import parse_ownership_submission
from tests.support import DATASET_SUBSET, submission, submission_accessions, write_dataset_zip

LISTING = """
<table>
<tr><td><a href="/files/datastandardsinnovation/data/insider-transactions-data-sets/2026q3_form345.zip">2026 Q3</a></td></tr>
<tr><td><a href="/files/structureddata/data/insider-transactions-data-sets/2026q1_form345.zip">2026 Q1</a></td></tr>
<tr><td><a href="/files/structureddata/data/insider-transactions-data-sets/2006q1_form345.zip">2006 Q1</a></td></tr>
<tr><td><a href="/files/structureddata/data/insider-transactions-data-sets/2026q1_form345.zip">dup</a></td></tr>
<tr><td><a href="/files/other/2026q1_form13f.zip">not ours</a></td></tr>
</table>
"""


def test_list_datasets() -> None:
    refs = bulk.list_datasets(LISTING)
    assert [r.label for r in refs] == ["2006q1", "2026q1", "2026q3"]
    assert refs[-1].url == (
        "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/"
        "2026q3_form345.zip"
    )
    assert refs[0].url.startswith("https://www.sec.gov/files/structureddata/")


@pytest.mark.parametrize(
    ("quarter", "start", "end"),
    [
        (1, date(2024, 1, 1), date(2024, 3, 31)),
        (2, date(2024, 4, 1), date(2024, 6, 30)),
        (3, date(2024, 7, 1), date(2024, 9, 30)),
        (4, date(2024, 10, 1), date(2024, 12, 31)),
    ],
)
def test_dataset_quarter_bounds(quarter: int, start: date, end: date) -> None:
    ref = bulk.DatasetRef(2024, quarter, "u")
    assert (ref.start, ref.end) == (start, end)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("27-DEC-2024", date(2024, 12, 27)),
        ("01-jan-2020", date(2020, 1, 1)),
        ("", None),
        (None, None),
        ("2024-12-27", None),
        ("31-FEB-2024", None),
        ("27-XYZ-2024", None),
    ],
)
def test_dataset_dates(value: str | None, expected: date | None) -> None:
    assert bulk._date(value) == expected


def _filings() -> dict[str, OwnershipFiling]:
    return {f.accession: f for f in bulk.read_dataset(DATASET_SUBSET)}


def test_reads_fixture_subset_in_accession_order() -> None:
    filings = list(bulk.read_dataset(DATASET_SUBSET))
    assert len(filings) == 13
    assert [f.accession for f in filings] == sorted(f.accession for f in filings)
    assert all(f.dataset == "sec-form345" for f in filings)
    assert all(f.accepted_at is None and f.issuer_sic is None for f in filings)


def test_misspelled_exercise_date_column_and_footnote_lists() -> None:
    f = _filings()["0000950170-24-127503"]
    option = next(r for r in f.rows if r.is_derivative)
    assert option.exercise_date == date(2020, 10, 1)  # from DERIV_TRANS.EXCERCISE_DATE
    assert option.expiration_date == date(2029, 10, 1)
    assert option.footnote_ids == ["F5"]
    sale = next(r for r in f.rows if r.txn_code == "S")
    assert sale.footnote_ids == ["F1", "F2"]
    assert (sale.is_10b5_1, sale.plan_basis) == (True, "footnote")


def test_csv_quoted_footnotes() -> None:
    f = _filings()["0001493152-24-052789"]
    assert f.footnotes["F1"].startswith('Restricted stock units ("RSUs") granted on December 27')
    assert f.remarks == "Exhibit 24 - Power of Attorney"


def test_checkbox_takes_precedence_over_remarks() -> None:
    f = _filings()["0001140361-24-044835"]
    assert f.aff10b5one is True
    assert "10b5-1" in (f.remarks or "")
    assert {r.plan_basis for r in f.rows if not r.is_holding} == {"checkbox"}


def _row_key(r: OwnershipRow) -> tuple:
    return (
        r.is_derivative,
        r.is_holding,
        r.security_title or "",
        r.txn_date or date.min,
        r.txn_code or "",
        r.shares_owned_after or Decimal(0),
    )


def _close(a: Decimal | None, b: Decimal | None) -> bool:
    """The data sets round numbers to 2 decimals; the XML has full precision."""
    if a is None or b is None:
        return a is b
    return abs(a - b) <= Decimal("0.005")


@pytest.mark.parametrize("accession", submission_accessions())
def test_bulk_matches_xml(accession: str) -> None:
    """The same filing read from its XML and from the data set yields the same content."""
    xml = parse_ownership_submission(submission(accession))
    data = _filings()[accession]
    for attr in (
        "form_type",
        "issuer_cik",
        "issuer_name",
        "issuer_ticker",
        "period_of_report",
        "filed_date",
        "date_of_orig_sub",
        "footnotes",
        "remarks",
    ):
        assert getattr(data, attr) == getattr(xml, attr), attr
    assert data.owners == xml.owners
    assert len(data.rows) == len(xml.rows)
    for d, x in zip(sorted(data.rows, key=_row_key), sorted(xml.rows, key=_row_key), strict=True):
        for attr in (
            "is_derivative",
            "is_holding",
            "security_title",
            "txn_date",
            "txn_code",
            "acquired_disposed",
            "direct_indirect",
            "nature_of_ownership",
            "exercise_date",
            "expiration_date",
            "underlying_title",
            "trade_type",
            "is_10b5_1",
            "plan_basis",
        ):
            assert getattr(d, attr) == getattr(x, attr), (attr, x.seq)
        for attr in ("shares", "price", "shares_owned_after", "conversion_price"):
            assert _close(getattr(d, attr), getattr(x, attr)), (attr, x.seq)
        assert sorted(d.footnote_ids) == sorted(x.footnote_ids)


def _own(di: str | None, nature: str | None) -> OwnershipRow:
    return OwnershipRow(
        seq=0, is_derivative=False, is_holding=True, direct_indirect=di, nature_of_ownership=nature
    )


def _natures(rows: list[OwnershipRow]) -> list[str | None]:
    return [r.nature_of_ownership for r in rows]


def test_realign_natures_moves_shifted_natures_onto_indirect_rows() -> None:
    # As in 0001437749-24-035472: the direct row comes first, so every nature sits a row early.
    rows = [_own("D", "SPOUSE"), _own("I", "FROMEX"), _own("I", "FRMO"), _own("I", None)]
    assert bulk.realign_natures(rows)
    assert _natures(rows) == [None, "SPOUSE", "FROMEX", "FRMO"]


def test_realign_natures_leaves_consistent_or_ambiguous_rows_alone() -> None:
    fine = [_own("I", "Trust"), _own("D", None), _own("I", "IRA")]
    assert not bulk.realign_natures(fine)
    assert _natures(fine) == ["Trust", None, "IRA"]
    # More natures than indirect rows: can't tell where they belong.
    ambiguous = [_own("D", "Directly"), _own("I", "Trust")]
    assert not bulk.realign_natures(ambiguous)
    assert _natures(ambiguous) == ["Directly", "Trust"]


# --- synthetic data sets -------------------------------------------------------------------

SUB_COLS = [
    "ACCESSION_NUMBER",
    "FILING_DATE",
    "PERIOD_OF_REPORT",
    "DATE_OF_ORIG_SUB",
    "DOCUMENT_TYPE",
    "ISSUERCIK",
    "ISSUERNAME",
    "ISSUERTRADINGSYMBOL",
    "REMARKS",
    "AFF10B5ONE",
]
OWNER_COLS = [
    "ACCESSION_NUMBER",
    "RPTOWNERCIK",
    "RPTOWNERNAME",
    "RPTOWNER_RELATIONSHIP",
    "RPTOWNER_TITLE",
    "RPTOWNER_TXT",
]
TRANS_COLS = [
    "ACCESSION_NUMBER",
    "NONDERIV_TRANS_SK",
    "SECURITY_TITLE",
    "TRANS_DATE",
    "TRANS_CODE",
    "TRANS_SHARES",
    "TRANS_SHARES_FN",
    "TRANS_PRICEPERSHARE",
    "TRANS_PRICEPERSHARE_FN",
    "TRANS_ACQUIRED_DISP_CD",
    "SHRS_OWND_FOLWNG_TRANS",
    "DIRECT_INDIRECT_OWNERSHIP",
]
HOLD_COLS = ["ACCESSION_NUMBER", "NONDERIV_HOLDING_SK", "SECURITY_TITLE", "SHRS_OWND_FOLWNG_TRANS"]


def _sub(acc: str, **kw: str) -> dict[str, str]:
    row = {
        "ACCESSION_NUMBER": acc,
        "FILING_DATE": "15-NOV-2024",
        "PERIOD_OF_REPORT": "14-NOV-2024",
        "DOCUMENT_TYPE": "4",
        "ISSUERCIK": "123",
        "ISSUERNAME": "Test  Co",
        "ISSUERTRADINGSYMBOL": "tst",
    }
    row.update(kw)
    return row


def _owner(acc: str, cik: str = "456", rel: str = "Director,Officer") -> dict[str, str]:
    return {
        "ACCESSION_NUMBER": acc,
        "RPTOWNERCIK": cik,
        "RPTOWNERNAME": "Doe Jane",
        "RPTOWNER_RELATIONSHIP": rel,
        "RPTOWNER_TITLE": "CEO",
    }


def test_synthetic_dataset(tmp_path: Path) -> None:
    path = write_dataset_zip(
        tmp_path / "2024q4_form345.zip",
        {
            "SUBMISSION.tsv": (
                SUB_COLS,
                [
                    _sub("A-1", REMARKS='Line one\nline "two"', AFF10B5ONE="1"),
                    _sub("A-2", ISSUERCIK=""),  # no issuer: skipped
                    _sub("A-3"),  # no owners: skipped
                    _sub("A-4", FILING_DATE=""),  # no filing date: skipped
                    _sub("A-5", DOCUMENT_TYPE=""),  # no form type: skipped
                    _sub("A-6", ISSUERTRADINGSYMBOL="NONE", AFF10B5ONE="false"),
                ],
            ),
            "REPORTINGOWNER.tsv": (
                OWNER_COLS,
                [
                    _owner("A-1"),
                    _owner("A-1", cik="789", rel="TenPercentOwner"),
                    _owner("A-1", cik="n/a"),  # unusable owner row: ignored
                    _owner("A-2"),
                    _owner("A-4"),
                    _owner("A-5"),
                    _owner("A-6", rel="Other"),
                ],
            ),
            "NONDERIV_TRANS.tsv": (
                TRANS_COLS,
                [
                    {
                        "ACCESSION_NUMBER": "A-1",
                        "NONDERIV_TRANS_SK": "20",
                        "SECURITY_TITLE": "Common",
                        "TRANS_DATE": "13-NOV-2024",
                        "TRANS_CODE": "s",
                        "TRANS_SHARES": "1,000",
                        "TRANS_SHARES_FN": "F2, F1",
                        "TRANS_PRICEPERSHARE": "12.5",
                        "TRANS_PRICEPERSHARE_FN": "F1",
                        "TRANS_ACQUIRED_DISP_CD": "D",
                        "SHRS_OWND_FOLWNG_TRANS": "500",
                        "DIRECT_INDIRECT_OWNERSHIP": "D",
                    },
                    {
                        "ACCESSION_NUMBER": "A-1",
                        "NONDERIV_TRANS_SK": "10",
                        "SECURITY_TITLE": "Common",
                        "TRANS_DATE": "12-NOV-2024",
                        "TRANS_CODE": "P",
                        "TRANS_SHARES": "10",
                        "TRANS_PRICEPERSHARE": "",
                        "TRANS_ACQUIRED_DISP_CD": "A",
                        "SHRS_OWND_FOLWNG_TRANS": "1500",
                        "DIRECT_INDIRECT_OWNERSHIP": "I",
                    },
                ],
            ),
            "NONDERIV_HOLDING.tsv": (
                HOLD_COLS,
                [
                    {
                        "ACCESSION_NUMBER": "A-1",
                        "NONDERIV_HOLDING_SK": "1",
                        "SECURITY_TITLE": "Common",
                        "SHRS_OWND_FOLWNG_TRANS": "42",
                    }
                ],
            ),
            "FOOTNOTES.tsv": (
                ["ACCESSION_NUMBER", "FOOTNOTE_ID", "FOOTNOTE_TXT"],
                [{"ACCESSION_NUMBER": "A-1", "FOOTNOTE_ID": "F1", "FOOTNOTE_TXT": "Avg\tprice"}],
            ),
        },
    )
    filings = list(bulk.read_dataset(path))
    assert [f.accession for f in filings] == ["A-1", "A-6"]
    f, g = filings
    assert f.issuer_cik == "0000000123"
    assert f.issuer_name == "Test Co"  # whitespace collapsed
    assert f.issuer_ticker == "TST"
    assert f.remarks == 'Line one line "two"'
    assert f.aff10b5one is True
    assert f.footnotes == {"F1": "Avg price"}
    assert [(o.cik, o.is_director, o.is_officer, o.is_ten_percent_owner) for o in f.owners] == [
        ("0000000456", True, True, False),
        ("0000000789", False, False, True),
    ]
    # Transactions by SK, then holdings.
    assert [(r.seq, r.txn_code, r.is_holding) for r in f.rows] == [
        (0, "P", False),
        (1, "S", False),
        (2, None, True),
    ]
    buy, sale, holding = f.rows
    assert buy.value is None  # no price
    assert (sale.shares, sale.value) == (Decimal(1000), Decimal("12500.00"))
    assert sale.footnote_ids == ["F2", "F1"]
    assert [(r.is_10b5_1, r.plan_basis) for r in f.rows] == [
        (True, "checkbox"),
        (True, "checkbox"),
        (False, None),
    ]
    assert holding.shares_owned_after == Decimal(42)
    assert g.issuer_ticker is None
    assert g.aff10b5one is False
    assert g.owners[0].is_other
    assert g.rows == []


def test_missing_submission_table(tmp_path: Path) -> None:
    path = write_dataset_zip(tmp_path / "x.zip", {"FOOTNOTES.tsv": (["ACCESSION_NUMBER"], [])})
    with pytest.raises(bulk.DatasetError, match="SUBMISSION"):
        list(bulk.read_dataset(path))


def test_refuses_oversized_members(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_dataset_zip(
        tmp_path / "x.zip", {"SUBMISSION.tsv": (SUB_COLS, [_sub(f"A-{i}") for i in range(50)])}
    )
    monkeypatch.setattr(bulk, "MAX_MEMBER_BYTES", 1000)
    with pytest.raises(bulk.DatasetError, match="expand"):
        list(bulk.read_dataset(path))


def test_members_in_subfolders(tmp_path: Path) -> None:
    path = tmp_path / "nested.zip"
    with zipfile.ZipFile(DATASET_SUBSET) as src, zipfile.ZipFile(path, "w") as dst:
        for name in src.namelist():
            dst.writestr(f"2024q4_form345/{name.lower()}", src.read(name))
    assert len(list(bulk.read_dataset(path))) == 13
