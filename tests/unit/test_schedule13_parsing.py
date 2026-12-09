"""Schedules 13D and 13G from real EDGAR submissions (13D-1, 13D-2): the structured XML forms
(December 2024 onward) and legacy HTML and text filings, read best-effort. Expected values were
checked by hand against each document's cover pages."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from carney.sources.sec.schedule13.model import HIGH, LOW, NONE, TEXT, XML
from carney.sources.sec.schedule13.parser import (
    Schedule13ParseError,
    parse_schedule13_submission,
)
from tests.support import schedule13_accessions, schedule13_submission

# accession: (form, method, issuer CIK, filer CIK, CUSIP, shares, percent, persons)
EXPECTED = {
    "0000921895-23-001494": (
        "SC 13D/A",
        TEXT,
        "0001075415",
        "0001799456",
        "25525P107",
        23_389_900,
        "9.8",
        2,
    ),
    "0000950170-23-028010": (
        "SC 13D",
        TEXT,
        "0001468492",
        "0001016157",
        "42254E104",
        558_196,
        "5.4",
        1,
    ),
    "0000950170-23-028013": (
        "SC 13D",
        TEXT,
        "0001468492",
        "0001933883",
        "42254E104",
        567_178,
        "5.5",
        1,
    ),
    "0001076809-26-000175": (
        "SCHEDULE 13G/A",
        XML,
        "0001846416",
        "0001076809",
        "G4405D107",
        0,
        "0",
        2,
    ),
    "0001076809-26-000176": (
        "SCHEDULE 13G",
        XML,
        "0002099093",
        "0001076809",
        "G44055104",
        1_350_005,
        "5.4",
        2,
    ),
    "0001076809-26-000177": (
        "SCHEDULE 13G/A",
        XML,
        "0002080216",
        "0001076809",
        "G1R08A101",
        850_000,
        "5.8",
        2,
    ),
    "0001091818-23-000113": (
        "SC 13D",
        TEXT,
        "0001444839",
        "0001975702",
        "10568F208",
        4_242_858,
        "8.91",
        1,
    ),
    "0001104659-23-071244": (
        "SC 13G",
        TEXT,
        "0001855474",
        "0001218275",
        "73919C100",
        727_998,
        "6.86",
        6,
    ),
    "0001104659-26-129222": (
        "SCHEDULE 13D",
        XML,
        "0001849221",
        "0001844136",
        "713715100",
        5_267_050,
        "9.9",
        1,
    ),
    "0001213900-23-048912": (
        "SC 13G",
        TEXT,
        "0001355839",
        "0001971966",
        "69764K106",
        1_570_755,
        "17.0",
        1,
    ),
    "0001213900-26-121050": (
        "SCHEDULE 13D",
        XML,
        "0001983550",
        "0002056716",
        "G90475115",
        9_905_903,
        "15.56",
        4,
    ),
    "0001213900-26-121537": (
        "SCHEDULE 13D/A",
        XML,
        "0001009759",
        "0001281084",
        "14067D607",
        19_333_334,
        "39.7",
        3,
    ),
    "0001214659-26-014519": (
        "SCHEDULE 13G",
        XML,
        "0001437402",
        "0001232621",
        "039697107",
        14_336_247,
        "5.7",
        6,
    ),
    "0001437749-26-037427": (
        "SCHEDULE 13D/A",
        XML,
        "0001031235",
        "0001019264",
        "37955N106",
        Decimal("1068450.29"),
        "9.4",
        6,
    ),
    "0001493152-23-021164": (
        "SC 13G",
        TEXT,
        "0001505065",
        "0001131362",
        "10501L106",
        1_005_435,
        "6.1",
        2,
    ),
    "0001493152-23-021258": (
        "SC 13D/A",
        TEXT,
        "0001069394",
        "0001112317",
        "33938T104",
        4_420_895,
        "36.0",
        1,
    ),
    "0001493152-26-052855": (
        "SCHEDULE 13D",
        XML,
        "0001337298",
        "0002153965",
        "36116M106",
        4_271_275,
        "9.7",
        4,
    ),
    "0001751995-23-000007": (
        "SC 13G/A",
        TEXT,
        "0001029744",
        "0001750419",
        "83545R207",
        1_358_673,
        "11.22",
        1,
    ),
    "0001980840-23-000005": (
        "SC 13G/A",
        TEXT,
        "0001106838",
        "0001980840",
        "83548R204",
        1_603_006,
        "5.83",
        1,
    ),
}


def test_every_fixture_has_expectations() -> None:
    assert sorted(EXPECTED) == schedule13_accessions()


@pytest.mark.parametrize("accession", sorted(EXPECTED))
def test_cover_pages(accession: str) -> None:
    form, method, issuer, filer, cusip, shares, percent, persons = EXPECTED[accession]
    f = parse_schedule13_submission(schedule13_submission(accession))
    assert (f.accession, f.form_type, f.method) == (accession, form, method)
    assert (f.issuer_cik, f.filer_cik, f.cusip) == (issuer, filer, cusip)
    assert f.shares == Decimal(shares)
    assert f.percent == Decimal(percent)
    assert len(f.persons) == persons
    # Every cover page read, from XML or consistent text.
    assert f.confidence == HIGH
    assert f.filed_date is not None
    assert f.accepted_at is not None


def test_a_13d_in_xml() -> None:
    f = parse_schedule13_submission(schedule13_submission("0001437749-26-037427"))
    assert (f.schedule, f.amendment, f.amendment_no) == ("13D", True, 4)
    assert f.event_date == date(2026, 11, 13)
    assert f.previous_accession == "0000770200-17-000007"
    assert f.issuer_name == "Global Self Storage, Inc."
    assert f.class_title == "Common Stock, $0.01 par value per share"
    assert f.purpose is not None
    assert f.purpose.startswith("The Reporting Persons acquired")
    first, *_, last = f.persons
    assert (first.name, first.cik, first.types) == ("WINMILL MARK CAMPBELL", "0001019264", "IN")
    assert (first.sole_voting, first.shared_voting) == (Decimal("379082.29"), Decimal("689368"))
    assert (last.name, last.cik, last.shares) == ("TUXIS CORP", "0000736952", Decimal("303758"))


def test_a_13g_in_xml() -> None:
    f = parse_schedule13_submission(schedule13_submission("0001214659-26-014519"))
    assert (f.schedule, f.amendment, f.rule) == ("13G", False, "Rule 13d-1(c)")
    assert f.event_date == date(2026, 11, 9)
    assert f.purpose is None


def test_the_group_stake_is_the_largest_not_the_sum() -> None:
    # A person and three companies he controls; he reports all their shares.
    f = parse_schedule13_submission(schedule13_submission("0001213900-26-121050"))
    assert [p.shares for p in f.persons] == [
        Decimal(9_905_903),
        Decimal(208_333),
        Decimal(518_452),
        Decimal(424_214),
    ]
    assert f.shares == Decimal(9_905_903)


def test_a_legacy_text_filing() -> None:
    f = parse_schedule13_submission(schedule13_submission("0001104659-23-071244"))
    assert f.filed_date == date(2023, 6, 14)
    assert [p.name for p in f.persons][:2] == [
        "Radcliffe Capital Management, L.P",
        "RGC Management Company, LLC",
    ]
    # Row 9 and row 11 of each cover page.
    assert {p.shares for p in f.persons} == {Decimal(727_998), Decimal(712_207)}


def test_legacy_names_lose_cover_page_labels() -> None:
    f = parse_schedule13_submission(schedule13_submission("0001493152-23-021258"))
    assert f.amendment_no == 17
    assert f.persons[0].name == "Daniel B. O’Brien"


def test_unreadable_cover_pages_mean_no_confidence() -> None:
    raw = schedule13_submission("0001493152-23-021258")
    start = raw.index(b"<DOCUMENT>")
    blanked = (
        raw[:start] + b"<DOCUMENT>\n<TYPE>SC 13D/A\n<TEXT>\nNothing here.\n</TEXT>\n</DOCUMENT>\n"
    )
    f = parse_schedule13_submission(blanked)
    assert (f.method, f.confidence, f.shares, f.persons) == (TEXT, NONE, None, [])
    # The header still identifies the filing.
    assert (f.issuer_cik, f.filer_cik) == ("0001069394", "0001112317")


def test_partly_readable_cover_pages_mean_low_confidence() -> None:
    raw = schedule13_submission("0001104659-23-071244").decode("latin-1")
    # Spoil the percent of class of the last cover page (not Item 4's, further on).
    cut = raw.index("6.71%", raw.index("6.71%") + 1)
    spoiled = (raw[:cut] + "n/a" + raw[cut + 5 :]).encode("latin-1")
    f = parse_schedule13_submission(spoiled)
    assert f.confidence == LOW
    assert f.percent == Decimal("6.86")


def test_not_a_schedule() -> None:
    with pytest.raises(Schedule13ParseError):
        parse_schedule13_submission(b"<SEC-DOCUMENT>\nnothing\n</SEC-DOCUMENT>\n")
