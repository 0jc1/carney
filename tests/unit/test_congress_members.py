"""Members of Congress (CG-7): parsing congress-legislators and matching filers to members."""

from __future__ import annotations

from datetime import date

import pytest

from carney.db.models.congress import HOUSE, SENATE
from carney.sources.congress.members import (
    Filer,
    MemberIndex,
    MembersFormatError,
    Term,
    _Candidate,
    parse_assignments,
    parse_members,
    parse_state_district,
)
from carney.sources.congress.names import (
    first_names_agree,
    last_names_agree,
    person_key,
    person_words,
)
from tests.support import MEMBERS_FIXTURES

SINCE = date(2020, 1, 1)


def _file(name: str) -> bytes:
    return (MEMBERS_FIXTURES / name).read_bytes()


def test_current_members_with_their_terms_since_the_start() -> None:
    members = {
        m.bioguide_id: m
        for m in parse_members(_file("legislators-current.json"), current=True, since=SINCE)
    }
    pelosi = members["P000197"]
    assert pelosi.full_name == "Nancy Pelosi"
    assert pelosi.current
    # Only terms ending on or after the start date are kept.
    assert all(t.end >= SINCE for t in pelosi.terms)
    assert pelosi.terms[0].start == date(2019, 1, 3)
    assert pelosi.latest == Term(HOUSE, "CA", 11, "Democrat", date(2025, 1, 3), date(2027, 1, 3))
    tuberville = members["T000278"]
    assert tuberville.latest.chamber == SENATE
    assert tuberville.latest.district is None
    assert members["S001145"].nickname == "Jan"


def test_historical_members_who_left_before_the_start_are_left_out() -> None:
    members = parse_members(_file("legislators-historical.json"), current=False, since=SINCE)
    assert {m.bioguide_id for m in members} == {"B001135", "L000589"}  # not Paul Ryan (2019)
    burr = next(m for m in members if m.bioguide_id == "B001135")
    assert not burr.current
    assert burr.latest.end == date(2023, 1, 3)


def test_bad_files_are_refused() -> None:
    with pytest.raises(MembersFormatError):
        parse_members(b"<html>", current=True, since=SINCE)
    with pytest.raises(MembersFormatError):
        parse_members(b"{}", current=True, since=SINCE)


def test_committee_assignments_are_full_committees_only() -> None:
    seats = parse_assignments(
        _file("committees-current.json"), _file("committee-membership-current.json")
    )
    codes = {s.code for s in seats}
    assert "HSIF" in codes
    assert not any(len(c) > 4 for c in codes)  # subcommittees (HSIF02, ...) are left out
    aoc = [s for s in seats if s.bioguide_id == "O000172"]
    assert {s.name for s in aoc} >= {"House Committee on Energy and Commerce"}
    assert all(s.chamber in {HOUSE, SENATE, "joint"} for s in seats)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("MO04", ("MO", 4)),
        ("AK00", ("AK", 0)),
        ("ca12", ("CA", 12)),
        ("", (None, None)),
        ("XX", ("XX", None)),
    ],
)
def test_state_district(raw: str, expected: tuple) -> None:
    assert parse_state_district(raw) == expected


def test_person_names() -> None:
    assert person_words("Hon. Richard W. Allen, Jr.") == ("RICHARD", "W", "ALLEN")
    assert person_key("Ocasio-Cortez") == "OCASIO CORTEZ"
    assert person_key("O'Rourke") == "OROURKE"
    assert person_key("Sánchez") == "SANCHEZ"
    assert last_names_agree("Wasserman Schultz", "Schultz")
    assert last_names_agree("Ocasio-Cortez", "Ocasio Cortez")
    assert not last_names_agree("Allen", "Allred")
    assert first_names_agree("Richard W.", "Rick")
    assert first_names_agree("Jan", "Janice", None)
    assert first_names_agree("Tommy", "Thomas", "Tommy")
    assert not first_names_agree("Mark", "Mike")


def _index(*candidates: tuple) -> MemberIndex:
    index = MemberIndex()
    for pid, first, last, term in candidates:
        c = _Candidate(pid, first, None, last, term)
        index.by_seat[(term.chamber, term.state, term.district)].append(c)
        index.by_chamber[term.chamber].append(c)
    return index


ALLEN = Term(HOUSE, "GA", 12, "Republican", date(2025, 1, 3), date(2027, 1, 3))
OLD_SEAT = Term(HOUSE, "GA", 12, "Democrat", date(2013, 1, 3), date(2015, 1, 3))
SMITH_NJ = Term(HOUSE, "NJ", 4, "Republican", date(2025, 1, 3), date(2027, 1, 3))
SMITH_WA = Term(HOUSE, "WA", 9, "Democrat", date(2025, 1, 3), date(2027, 1, 3))
SMITH_NE = Term(HOUSE, "NE", 3, "Republican", date(2025, 1, 3), date(2027, 1, 3))
TUBERVILLE = Term(SENATE, "AL", None, "Republican", date(2021, 1, 3), date(2027, 1, 3))
BURR = Term(SENATE, "NC", None, "Republican", date(2017, 1, 3), date(2023, 1, 3))
INDEX = _index(
    (1, "Rick", "Allen", ALLEN),
    (2, "John", "Barrow", OLD_SEAT),
    (3, "Christopher", "Smith", SMITH_NJ),
    (4, "Adam", "Smith", SMITH_WA),
    (5, "Adrian", "Smith", SMITH_NE),
    (6, "Tommy", "Tuberville", TUBERVILLE),
    (7, "Richard", "Burr", BURR),
)
DAY = date(2026, 3, 31)


def test_house_filer_by_seat_and_name() -> None:
    assert INDEX.match(Filer(HOUSE, "Allen", "Richard W.", "GA", 12, DAY)) == 1
    # The seat's member must also have the filer's last name.
    assert INDEX.match(Filer(HOUSE, "Barrow", "John", "GA", 12, DAY)) is None
    assert INDEX.match(Filer(HOUSE, "Barrow", "John", "GA", 12, date(2014, 6, 1))) == 2


def test_house_filer_with_a_wrong_district_falls_back_to_the_state() -> None:
    assert INDEX.match(Filer(HOUSE, "Smith", "Christopher H.", "NJ", 5, DAY)) == 3
    # Without a state, three Smiths: the first name decides.
    assert INDEX.match(Filer(HOUSE, "Smith", "Adrian", None, None, DAY)) == 5
    assert INDEX.match(Filer(HOUSE, "Smith", "Bob", None, None, DAY)) is None


def test_senate_filer_by_name_and_term() -> None:
    assert INDEX.match(Filer(SENATE, "Tuberville", "Tommy", None, None, DAY)) == 6
    assert INDEX.match(Filer(SENATE, "Tuberville", "Tommy", "AL", None, DAY)) == 6
    assert INDEX.match(Filer(SENATE, "Tuberville", "Tommy", "TX", None, DAY)) is None
    # Within the grace period after leaving office, but not years later.
    assert INDEX.match(Filer(SENATE, "Burr", "Richard", None, None, date(2023, 2, 15))) == 7
    assert INDEX.match(Filer(SENATE, "Burr", "Richard", None, None, DAY)) is None
    # Chambers apart.
    assert INDEX.match(Filer(HOUSE, "Tuberville", "Tommy", "AL", 1, DAY)) is None
