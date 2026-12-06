from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from carney.sources.sec import edgar
from tests.support import SEC_FIXTURES, submission


def test_accession_and_cik_helpers() -> None:
    assert edgar.is_accession("0000950170-24-127503")
    assert not edgar.is_accession("000095017024127503")
    assert not edgar.is_accession("0000950170-24-12750")
    assert edgar.normalize_cik("108312") == "0000108312"
    assert edgar.normalize_cik(108312) == "0000108312"
    assert edgar.normalize_cik(" 0000108312 ") == "0000108312"
    with pytest.raises(ValueError, match="not a CIK"):
        edgar.normalize_cik("10831a")


def test_urls() -> None:
    assert (
        edgar.submission_url("0000108312", "0000950170-24-127503")
        == "https://www.sec.gov/Archives/edgar/data/108312/0000950170-24-127503.txt"
    )
    assert (
        edgar.filing_index_url("0000108312", "0000950170-24-127503")
        == "https://www.sec.gov/Archives/edgar/data/108312/000095017024127503/"
        "0000950170-24-127503-index.htm"
    )
    assert (
        edgar.daily_index_url(date(2024, 11, 15))
        == "https://www.sec.gov/Archives/edgar/daily-index/2024/QTR4/master.20241115.idx"
    )
    assert edgar.daily_index_url(date(2025, 3, 31)).endswith("/2025/QTR1/master.20250331.idx")


def test_parse_master_index() -> None:
    entries = edgar.parse_master_index((SEC_FIXTURES / "master.20241115.idx").read_text())
    assert len(entries) == 24
    first = entries[0]
    assert first.cik == "0001000275"
    assert first.company_name == "ROYAL BANK OF CANADA"
    assert first.form_type == "424B2"
    assert first.filed_date == date(2024, 11, 15)
    assert first.accession == "0000950103-24-016330"
    forms = {e.form_type for e in entries}
    assert {"4", "4/A", "3", "5", "424B2"} <= forms


def test_parse_master_index_ignores_preamble_and_junk() -> None:
    text = (
        "Description: Daily Index\nCIK|Company Name|Form Type|Date Filed|File Name\n"
        "-----\n"
        "123|ACME|4|2024-11-15|edgar/data/123/0000000123-24-000001.txt\n"
        "not|a|row\n"
        "\n"
    )
    [entry] = edgar.parse_master_index(text)
    assert entry.cik == "0000000123"
    assert entry.filed_date == date(2024, 11, 15)


def test_acceptance_times_are_eastern() -> None:
    winter = edgar.parse_acceptance("20241115140849")
    assert winter.utcoffset() == timedelta(hours=-5)
    assert winter.astimezone(UTC) == datetime(2024, 11, 15, 19, 8, 49, tzinfo=UTC)
    summer = edgar.parse_acceptance("20240617093000")
    assert summer.utcoffset() == timedelta(hours=-4)


def test_parse_submission() -> None:
    parsed = edgar.parse_submission(submission("0000950170-24-127503"))
    header = parsed.header
    assert header.accession == "0000950170-24-127503"
    assert header.form_type == "4"
    assert header.filed_date == date(2024, 11, 15)
    assert header.period_of_report == date(2024, 11, 14)
    assert header.accepted_at == datetime(2024, 11, 15, 14, 8, 49, tzinfo=edgar.EASTERN)
    assert header.issuer_sic() == ("3620", "ELECTRICAL INDUSTRIAL APPARATUS")
    assert header.first("ISSUER", "CENTRAL INDEX KEY") == "0000108312"
    assert header.first("REPORTING-OWNER", "CENTRAL INDEX KEY") == "0001454930"
    doc = parsed.first_xml(b"<ownershipDocument")
    assert doc is not None
    assert doc.type == "4"
    assert doc.xml is not None
    assert doc.xml.startswith(b"<?xml")


def test_parse_submission_without_documents() -> None:
    parsed = edgar.parse_submission(b"<SEC-HEADER>\nACCESSION NUMBER: 1\n</SEC-HEADER>")
    assert parsed.documents == []
    assert parsed.first_xml(b"<ownershipDocument") is None
    assert parsed.header.accession == "1"
    assert parsed.header.issuer_sic() == (None, None)
