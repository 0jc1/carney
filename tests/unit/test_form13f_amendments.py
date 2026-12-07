from __future__ import annotations

import itertools
from datetime import date

from carney.sources.sec.form13f.amendments import (
    EMPTY,
    GUESSED,
    ORIGINAL,
    ORPHAN,
    PARTIAL,
    REFILED,
    Member,
    needs_keys,
    resolve,
)
from carney.sources.sec.form13f.model import NEW_HOLDINGS, RESTATEMENT


def member(
    filing_id: int,
    filed: date,
    *,
    amendment: str | bool | None = False,
    no: int | None = None,
    cusips: str = "",
    rows: int | None = None,
) -> Member:
    """``amendment``: False for an original, else the type as filed (None when unlabeled)."""
    keys = frozenset((c, 100, None) for c in cusips.split()) if cusips else frozenset()
    return Member(
        filing_id=filing_id,
        accession=f"0000000001-26-{filing_id:06d}",
        is_amendment=amendment is not False,
        filed_date=filed,
        amendment_no=no,
        amendment_type=None if amendment is False else amendment,
        row_count=len(keys) if rows is None else rows,
        keys=keys,
    )


def current(outcomes: dict) -> set[int]:
    return {fid for fid, o in outcomes.items() if o.is_current}


D1, D2, D3, D4 = date(2026, 7, 21), date(2026, 8, 3), date(2026, 8, 17), date(2026, 8, 24)


def test_original_alone() -> None:
    out = resolve([member(1, D1, cusips="A B")])
    assert out[1].effective_type == ORIGINAL
    assert (out[1].effective_from, out[1].effective_to, out[1].flags) == (D1, None, [])
    assert current(out) == {1}


def test_restatement_replaces_and_new_holdings_add() -> None:
    out = resolve(
        [
            member(1, D1, cusips="A B C"),
            member(2, D2, amendment=NEW_HOLDINGS, no=1, cusips="D"),
            member(3, D3, amendment=RESTATEMENT, no=2, cusips="A B C D E"),
            member(4, D4, amendment=NEW_HOLDINGS, no=3, cusips="F"),
        ]
    )
    assert current(out) == {3, 4}
    assert (out[1].superseded_by_id, out[1].effective_to) == (3, D3)
    assert (out[2].superseded_by_id, out[2].effective_to, out[2].amends_filing_id) == (3, D3, 1)
    assert (out[3].effective_type, out[3].amends_filing_id) == (RESTATEMENT, 1)
    assert (out[4].effective_type, out[4].amends_filing_id) == (NEW_HOLDINGS, 3)
    assert all(not o.flags for o in out.values())


def test_superseded_filings_point_at_the_latest_version() -> None:
    out = resolve(
        [
            member(1, D1, cusips="A B"),
            member(2, D2, amendment=RESTATEMENT, no=1, cusips="A B"),
            member(3, D3, amendment=RESTATEMENT, no=2, cusips="A B"),
        ]
    )
    assert [out[i].superseded_by_id for i in (1, 2, 3)] == [3, 3, None]
    assert [out[i].effective_to for i in (1, 2, 3)] == [D2, D3, None]


def test_mislabeled_new_holdings_is_a_restatement() -> None:
    """CRCM LP, Q2 2026: a restatement, then 'new holdings' repeating every position."""
    out = resolve(
        [
            member(1, D1, cusips=" ".join("ABCDEFGHIJKL")),
            member(2, D3, amendment=RESTATEMENT, no=1, cusips=" ".join("ABCDEFGHIJKL")),
            member(3, D3, amendment=NEW_HOLDINGS, no=2, cusips=" ".join("ABCDEFGHIJKLMN")),
        ]
    )
    assert current(out) == {3}
    assert out[3].effective_type == RESTATEMENT
    assert out[3].flags == [GUESSED]


def test_unlabeled_amendments_are_guessed_from_their_rows() -> None:
    adds = resolve([member(1, D1, cusips="A B C"), member(2, D2, amendment=None, cusips="X Y")])
    assert (adds[2].effective_type, adds[2].flags, current(adds)) == (
        NEW_HOLDINGS,
        [GUESSED],
        {1, 2},
    )
    restates = resolve(
        [member(1, D1, cusips="A B C"), member(2, D2, amendment=None, cusips="A B C D")]
    )
    assert (restates[2].effective_type, current(restates)) == (RESTATEMENT, {2})


def test_orphan_amendment_stands_alone_until_its_original_arrives() -> None:
    out = resolve([member(2, D2, amendment=NEW_HOLDINGS, no=1, cusips="D")])
    assert (out[2].effective_type, out[2].flags, current(out)) == (NEW_HOLDINGS, [ORPHAN], {2})
    out = resolve([member(2, D2, amendment=None, no=1, cusips="D")])
    assert out[2].effective_type == RESTATEMENT
    with_original = resolve(
        [member(2, D2, amendment=NEW_HOLDINGS, no=1, cusips="D"), member(1, D1, cusips="A")]
    )
    assert current(with_original) == {1, 2}
    assert with_original[2].flags == []


def test_refiled_original_replaces_the_first() -> None:
    out = resolve([member(1, D1, cusips="A B"), member(2, D2, cusips="A B")])
    assert current(out) == {2}
    assert (out[2].effective_type, out[2].flags, out[1].superseded_by_id) == (
        ORIGINAL,
        [REFILED],
        2,
    )


def test_restatement_without_rows_keeps_the_holdings() -> None:
    out = resolve([member(1, D1, cusips="A B"), member(2, D2, amendment=RESTATEMENT, no=1)])
    assert current(out) == {1, 2}
    assert out[2].flags == [EMPTY]


def test_much_smaller_restatement_is_flagged_partial() -> None:
    out = resolve(
        [
            member(1, D1, cusips=" ".join("ABCDEFGHIJKLMNOPQRST")),
            member(2, D2, amendment=RESTATEMENT, no=1, cusips="A B C"),
        ]
    )
    assert current(out) == {2}
    assert out[2].flags == [PARTIAL]
    small = resolve(
        [member(1, D1, cusips="A B C D"), member(2, D2, amendment=RESTATEMENT, cusips="A")]
    )
    assert small[2].flags == []


def test_arrival_order_does_not_matter() -> None:
    members = [
        member(1, D1, cusips="A B C"),
        member(2, D2, amendment=NEW_HOLDINGS, no=1, cusips="D"),
        member(3, D3, amendment=RESTATEMENT, no=2, cusips="A B C D"),
        member(4, D3, amendment=None, no=3, cusips="A B C D E"),
        member(5, D4, amendment=NEW_HOLDINGS, no=4, cusips="F"),
    ]
    expected = resolve(members)
    for order in itertools.permutations(members):
        assert resolve(list(order)) == expected


def test_needs_keys() -> None:
    assert not needs_keys([member(1, D1)])
    assert not needs_keys([member(1, D1), member(2, D2, amendment=RESTATEMENT)])
    assert needs_keys([member(1, D1), member(2, D2, amendment=NEW_HOLDINGS)])
    assert needs_keys([member(1, D1), member(2, D2, amendment=None)])
