from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from carney.sources.sec.form13f.bulk import DatasetReader, dataset_period, list_datasets
from carney.sources.sec.form13f.model import (
    COMBINATION,
    DATASET,
    HOLDINGS,
    NEW_HOLDINGS,
    NOTICE,
    RESTATEMENT,
    Form13F,
    make_holding,
    quarter_end,
)
from carney.sources.sec.form13f.xml_parser import Form13FParseError, parse_13f_submission
from carney.xmlsafe import UnsafeXmlError
from tests.support import (
    FORM13F_2022,
    FORM13F_2026,
    form13f_submission,
    form13f_submission_accessions,
    write_dataset_zip,
)

KITE_LAKE = "0000919574-26-005428"
CRCM_NEW = "0001483234-26-000006"
CAPITAL_NT = "0000017283-26-000007"
BEACON = "0000908758-26-000010"
HEIN_PARK = "0001567619-22-020062"


def read(path: Path) -> dict[str, Form13F]:
    return {f.accession: f for f in DatasetReader(path).filings()}


# --- data set listing --------------------------------------------------------------------------


def test_dataset_period_reads_both_naming_styles() -> None:
    assert dataset_period("2022q4") == (date(2022, 10, 1), date(2022, 12, 31))
    assert dataset_period("2023Q1") == (date(2023, 1, 1), date(2023, 3, 31))
    assert dataset_period("01jan2024-29feb2024") == (date(2024, 1, 1), date(2024, 2, 29))
    assert dataset_period("01jun2026-31aug2026") == (date(2026, 6, 1), date(2026, 8, 31))
    assert dataset_period("31aug2026-01jun2026") is None
    assert dataset_period("30feb2024-31mar2024") is None


def test_list_datasets_from_listing_page() -> None:
    page = """
      <a href="/files/structureddata/data/form-13f-data-sets/2023q4_form13f.zip">2023 Q4</a>
      <a href="/files/dera/data/form-13f-data-sets/01jan2024-29feb2024_form13f.zip">x</a>
      <a href="/files/datastandardsinnovation/data/form-13f-data-sets/01jun2026-31aug2026_form13f.zip">y</a>
      <a href="/files/structureddata/data/form-13f-data-sets/2023q4_form13f.zip">again</a>
      <a href="/files/structureddata/data/form-13f-data-sets/FORM13F_readme.htm">readme</a>
      <a href="/files/dera/data/form-13f-data-sets/2022Q3_form13f.zip">2022 Q3</a>
    """
    refs = list_datasets(page)
    assert [r.label for r in refs] == [
        "2022q3",
        "2023q4",
        "01jan2024-29feb2024",
        "01jun2026-31aug2026",
    ]
    assert refs[-1].url == (
        "https://www.sec.gov/files/datastandardsinnovation/data/form-13f-data-sets/"
        "01jun2026-31aug2026_form13f.zip"
    )
    assert (refs[2].start, refs[2].end) == (date(2024, 1, 1), date(2024, 2, 29))


# --- data sets -------------------------------------------------------------------------------


def test_reads_2022_subset() -> None:
    reader = DatasetReader(FORM13F_2022)
    filings = {f.accession: f for f in reader.filings()}
    assert len(filings) == 11
    assert reader.stats.rows == 270
    assert (reader.stats.malformed_lines, reader.stats.split_filings) == (0, 0)

    hein = filings[HEIN_PARK]
    assert (hein.form_type, hein.report_type, hein.quarter) == (
        "13F-HR",
        HOLDINGS,
        date(2022, 9, 30),
    )
    assert hein.filed_date == date(2022, 11, 14)
    assert hein.value_unit == 1000  # filed before 2023: values in thousands
    assert hein.dataset == DATASET
    assert (hein.entry_total, hein.value_total) == (11, 355536)
    assert sum(h.value for h in hein.holdings) == 355536
    assert sum(1 for h in hein.holdings if h.put_call) == 2
    assert sum(1 for h in hein.holdings if h.amount_type == "PRN") == 3

    notice = filings["0000225602-22-000012"]
    assert (notice.form_type, notice.report_type, notice.holdings) == ("13F-NT", NOTICE, [])
    assert len(notice.other_managers) == 8
    assert notice.entry_total is None

    combination = filings["0000950123-22-011050"]
    assert combination.report_type == COMBINATION
    assert len(combination.other_managers) == 1
    assert [m["seq"] for m in combination.included_managers] == [1]

    confidential = filings["0000897423-22-000048"]
    assert confidential.confidential_omitted is True
    assert [m["seq"] for m in confidential.included_managers] == [1, 2]

    restatement = filings["0001062993-22-023727"]
    assert (restatement.form_type, restatement.amendment_no, restatement.amendment_type) == (
        "13F-HR/A",
        1,
        RESTATEMENT,
    )
    untyped = filings["0001795594-22-000005"]
    assert (untyped.is_amendment, untyped.amendment_type) == (True, None)
    assert untyped.quarter == date(2022, 3, 31)


def test_rows_are_in_document_order() -> None:
    """The file lists a filing's rows out of order; INFOTABLE_SK gives the document order.
    These two filings are the same report filed twice: one in order, one rotated."""
    filings = read(FORM13F_2022)
    first = filings["0001767435-22-000007"].holdings
    second = filings["0001767435-22-000008"].holdings
    assert first[0].name == second[0].name == "3M CO"
    assert [h.row_no for h in second] == list(range(1, 106))
    assert [h[1:] for h in first] == [h[1:] for h in second]


def test_reads_2026_subset() -> None:
    filings = read(FORM13F_2026)
    assert len(filings) == 12
    kite = filings[KITE_LAKE]
    assert kite.value_unit == 1
    assert kite.confidential_omitted is True
    assert sum(1 for h in kite.holdings if h.put_call) == 4
    assert sum(1 for h in kite.holdings if h.amount_type == "PRN") == 3
    assert kite.holdings[0].put_call == "CALL"
    assert [filings[a].amendment_type for a in sorted(filings) if a.startswith("0001483234")] == [
        None,
        RESTATEMENT,
        NEW_HOLDINGS,
    ]
    assert len(filings["0001582681-26-000008"].other_managers) == 33


def test_quoted_fields_and_split_filings(tmp_path: Path) -> None:
    """Fields with quotes are CSV-quoted; a filing whose rows aren't contiguous comes out in
    parts, the later ones marked as continuations with row numbers carrying on."""
    sub = ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT"]
    info = [
        "ACCESSION_NUMBER",
        "INFOTABLE_SK",
        "NAMEOFISSUER",
        "TITLEOFCLASS",
        "CUSIP",
        "FIGI",
        "VALUE",
        "SSHPRNAMT",
        "SSHPRNAMTTYPE",
        "PUTCALL",
        "INVESTMENTDISCRETION",
        "OTHERMANAGER",
        "VOTING_AUTH_SOLE",
        "VOTING_AUTH_SHARED",
        "VOTING_AUTH_NONE",
    ]

    def row(acc: str, sk: int, title: str = "COM") -> dict[str, str]:
        return {
            "ACCESSION_NUMBER": acc,
            "INFOTABLE_SK": str(sk),
            "NAMEOFISSUER": "APPLE INC",
            "TITLEOFCLASS": title,
            "CUSIP": "37833100",
            "VALUE": "1,000",
            "SSHPRNAMT": "10",
            "SSHPRNAMTTYPE": "SH",
            "INVESTMENTDISCRETION": "SOLE",
        }

    a, b = "0000000001-24-000001", "0000000002-24-000001"
    path = write_dataset_zip(
        tmp_path / "2024q1_form13f.zip",
        {
            "SUBMISSION.tsv": (
                sub,
                [
                    {
                        "ACCESSION_NUMBER": acc,
                        "FILING_DATE": "14-FEB-2024",
                        "SUBMISSIONTYPE": "13F-HR",
                        "CIK": cik,
                        "PERIODOFREPORT": "31-DEC-2023",
                    }
                    for acc, cik in ((a, "1"), (b, "2"))
                ],
            ),
            "INFOTABLE.tsv": (
                info,
                [row(a, 1, '"W EXP 06/15/2025'), row(b, 5), row(a, 2)],
            ),
        },
    )
    reader = DatasetReader(path)
    parts = list(reader.filings())
    assert [(p.accession, p.continuation, [h.row_no for h in p.holdings]) for p in parts] == [
        (a, False, [1]),
        (b, False, [1]),
        (a, True, [2]),
    ]
    first = parts[0].holdings[0]
    assert first.title_of_class == '"W EXP 06/15/2025'
    assert (first.cusip, first.cusip_reported, first.flags) == (
        "037833100",
        "37833100",
        ["cusip_repaired"],
    )
    assert first.value == 1000
    assert parts[0].manager_name == "0000000001"  # no cover page
    assert reader.stats.split_filings == 1


# --- XML -------------------------------------------------------------------------------------

_COMPARED = (
    "form_type",
    "manager_cik",
    "manager_name",
    "period_of_report",
    "filed_date",
    "report_type",
    "amendment_no",
    "amendment_type",
    "entry_total",
    "value_total",
    "confidential_omitted",
    "other_included_count",
    "included_managers",
    "other_managers",
    "file_number",
    "crd_number",
    "sec_file_number",
    "holdings",
)


@pytest.mark.parametrize("accession", form13f_submission_accessions())
def test_xml_matches_data_set(accession: str) -> None:
    """Per-filing XML and the data sets give the same filing (13F-1)."""
    datasets = read(FORM13F_2022) | read(FORM13F_2026)
    xml = parse_13f_submission(form13f_submission(accession))
    bulk = datasets[accession]
    for name in _COMPARED:
        assert getattr(xml, name) == getattr(bulk, name), name
    assert xml.dataset == "edgar"
    assert xml.accepted_at is not None
    assert xml.name_is_conformed


def test_xml_details() -> None:
    kite = parse_13f_submission(form13f_submission(KITE_LAKE))
    assert kite.accepted_at.isoformat() == "2026-08-14T14:05:15-04:00"
    assert kite.included_managers == [
        {
            "seq": 1,
            "cik": "0001734681",
            "file_number": "028-18701",
            "name": "KL Special Opportunities Master Fund Ltd.",
        }
    ]
    notice = parse_13f_submission(form13f_submission(CAPITAL_NT))
    assert notice.report_type == NOTICE
    assert notice.holdings == []
    assert notice.other_managers[3] == {
        "file_number": "028-04457",
        "name": "CAPITAL INTERNATIONAL INC /CA/",
    }
    beacon = parse_13f_submission(form13f_submission(BEACON))
    assert beacon.other_managers[1] == {"cik": "0001539747", "name": "DoubleLine Capital LP"}
    assert len(beacon.included_managers) == 22


def test_xml_with_prefixed_elements() -> None:
    """Some filing agents write the information table with a namespace prefix."""
    raw = form13f_submission(KITE_LAKE)
    prefixed = raw.replace(b"<infoTable>", b"<n1:infoTable>").replace(
        b"</infoTable>", b"</n1:infoTable>"
    )
    assert prefixed != raw
    assert parse_13f_submission(prefixed).holdings == parse_13f_submission(raw).holdings


def test_xml_refuses_other_forms_and_unsafe_documents() -> None:
    raw = form13f_submission(KITE_LAKE)
    with pytest.raises(Form13FParseError):
        parse_13f_submission(
            raw.replace(b"CONFORMED SUBMISSION TYPE:\t13F-HR", b"CONFORMED SUBMISSION TYPE:\t10-K")
        )
    evil = raw.replace(
        b'<?xml version="1.0" ?>\n<informationTable',
        b'<?xml version="1.0" ?>\n<!DOCTYPE x [<!ENTITY a "b">]>\n<informationTable',
    )
    assert evil != raw
    with pytest.raises(UnsafeXmlError):
        parse_13f_submission(evil)


# --- cleaning --------------------------------------------------------------------------------


def test_make_holding_flags_bad_values() -> None:
    h = make_holding(
        7,
        name="  ACME   CORP ",
        title_of_class="COM",
        cusip="000000000",
        figi="bbg000b9xry4",
        value="12.6",
        amount="lots",
        amount_type="shares",
        put_call="Call",
        discretion="sole",
        other_managers=" 1, 2 ",
        voting_sole="1e3",
        voting_shared="-",
        voting_none="",
    )
    assert h.row_no == 7
    assert h.name == "ACME CORP"
    assert (h.cusip, h.cusip_reported) == ("000000000", None)
    assert h.figi == "BBG000B9XRY4"
    assert (h.value, h.amount, h.amount_type, h.put_call, h.discretion) == (
        13,
        None,
        None,
        "CALL",
        "SOLE",
    )
    assert (h.voting_sole, h.voting_shared, h.voting_none) == (1000, None, None)
    assert h.other_managers == "1, 2"
    assert h.flags == ["cusip_invalid", "bad_amount", "fraction", "bad_voting", "bad_code"]
    assert make_holding(
        1,
        name="X",
        title_of_class=None,
        cusip="037833100",
        figi="BBG1",
        value="1",
        amount="1",
        amount_type="SH",
        put_call="",
        discretion="SOLE",
        other_managers=None,
        voting_sole="0",
        voting_shared="0",
        voting_none="0",
    ).flags == ["bad_figi"]


def test_quarter_end() -> None:
    assert quarter_end(date(2024, 6, 30)) == date(2024, 6, 30)
    assert quarter_end(date(2024, 5, 2)) == date(2024, 6, 30)
    assert quarter_end(date(2024, 10, 1)) == date(2024, 12, 31)
    assert quarter_end(date(2024, 1, 1)) == date(2024, 3, 31)
