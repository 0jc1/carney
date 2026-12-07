from __future__ import annotations

import random
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, Filing13F, Holding13F, Quarter13F
from carney.sources.sec.form13f.bulk import DatasetReader
from carney.sources.sec.form13f.loader import load_filings
from carney.sources.sec.form13f.model import Form13F
from carney.sources.sec.form13f.xml_parser import parse_13f_submission
from tests.support import FORM13F_2022, FORM13F_2026, form13f_submission

pytestmark = pytest.mark.db

CRCM = ("0001483234-26-000003", "0001483234-26-000005", "0001483234-26-000006")
ALASKA = ("0001582681-26-000008", "0001582681-26-000009", "0001582681-26-000010")
MOUNTAINEER = ("0000919574-26-005107", "0000919574-26-005443")
OSMIUM = ("0001062993-22-021718", "0001062993-22-023727")
REFILED = ("0001767435-22-000007", "0001767435-22-000008")


def filings_of(path) -> list[Form13F]:
    return list(DatasetReader(path).filings())


def count(db: Session, model: type, *where) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def state(db: Session) -> dict[str, tuple]:
    """Per accession: how it applies, what replaced it, and its flags."""
    superseding = Filing.__table__.alias("superseding")
    rows = db.execute(
        select(
            Filing.accession,
            Filing13F.effective_type,
            superseding.c.accession,
            Filing13F.effective_to,
            Filing13F.flags,
        )
        .join(Filing13F, Filing13F.filing_id == Filing.id)
        .outerjoin(superseding, superseding.c.id == Filing.superseded_by_id)
    )
    return {acc: (kind, by, to, sorted(flags)) for acc, kind, by, to, flags in rows}


def test_loads_data_sets(db: Session) -> None:
    old, new = filings_of(FORM13F_2022), filings_of(FORM13F_2026)
    first = load_filings(db, old)
    second = load_filings(db, new)
    assert (first.inserted, first.rows) == (11, 270)
    assert (second.inserted, second.rows) == (12, 122)
    assert count(db, Filing) == count(db, Filing13F) == 23
    assert count(db, Holding13F) == 392

    hein = db.execute(
        select(Filing, Filing13F)
        .join(Filing13F, Filing13F.filing_id == Filing.id)
        .where(Filing.accession == "0001567619-22-020062")
    ).one()
    filing, f13 = hein
    assert (filing.source, filing.form_type, filing.issuer_id, filing.dataset) == (
        "sec",
        "13F-HR",
        None,
        "sec-form13f",
    )
    assert filing.public_date == date(2022, 11, 14)
    assert filing.url.endswith("/1826937/000156761922020062/0001567619-22-020062-index.htm")
    assert (f13.quarter, f13.report_type, f13.value_unit, f13.unit_fix) == (
        date(2022, 9, 30),
        "holdings",
        1000,
        1.0,
    )
    assert (f13.row_count, f13.value_sum, f13.flags) == (11, 355536, [])
    manager = db.get(Filer, f13.manager_id)
    assert (manager.cik, manager.name, manager.kind) == (
        "0001826937",
        "Hein Park Capital Management LP",
        "entity",
    )
    rows = db.scalars(
        select(Holding13F).where(Holding13F.filing_id == filing.id).order_by(Holding13F.row_no)
    ).all()
    assert [r.row_no for r in rows] == list(range(1, 12))
    assert rows[0].quarter == date(2022, 9, 30)
    assert sum(1 for r in rows if r.put_call) == 2


def test_checks_compare_rows_with_the_summary_page(db: Session) -> None:
    load_filings(db, filings_of(FORM13F_2022) + filings_of(FORM13F_2026))
    flags = {acc: s[3] for acc, s in state(db).items()}
    # A total of 0 with 14 rows worth $1.8bn, and an entry total of 1.
    assert flags["0001911876-26-000019"] == ["count_mismatch", "orphan_amendment", "total_mismatch"]
    # Off by one unit of rounding: fine.
    assert flags["0000950123-22-011050"] == []
    # An entry total of 0 with rows present is filing-agent noise, not a mismatch.
    assert flags["0001140361-22-037748"] == []
    # Everything confidential: total 0, one row worth 0.
    assert flags["0000897423-22-000048"] == []
    # Notice: no table expected.
    assert flags["0000017283-26-000007"] == []


def test_amendments_are_resolved(db: Session) -> None:
    load_filings(db, filings_of(FORM13F_2022) + filings_of(FORM13F_2026))
    s = state(db)
    # Restatement, then "new holdings" repeating every position: a restatement after all.
    assert s[CRCM[0]] == ("original", CRCM[2], date(2026, 8, 18), [])
    assert s[CRCM[1]] == ("restatement", CRCM[2], date(2026, 8, 18), [])
    assert s[CRCM[2]] == ("restatement", None, None, ["amendment_type_guessed"])
    # Original plus genuinely new holdings, then a restatement of everything.
    assert s[ALASKA[0]][1:3] == (ALASKA[2], date(2026, 8, 24))
    assert s[ALASKA[1]][:2] == ("new_holdings", ALASKA[2])
    assert s[ALASKA[2]] == ("restatement", None, None, ["count_mismatch"])  # 16 entries, 15 rows
    # Original plus new holdings: both current.
    assert s[MOUNTAINEER[0]] == ("original", None, None, [])
    assert s[MOUNTAINEER[1]] == ("new_holdings", None, None, [])
    assert s[OSMIUM[1]] == ("restatement", None, None, [])
    assert s[OSMIUM[0]][1] == OSMIUM[1]
    # The same report filed twice as 13F-HR: the later one counts.
    assert s[REFILED[0]][1] == REFILED[1]
    assert s[REFILED[1]] == ("original", None, None, ["refiled"])
    # An unlabeled amendment for an earlier quarter, whose original isn't loaded (and whose
    # summary page says 0).
    assert s["0001795594-22-000005"] == (
        "restatement",
        None,
        None,
        ["orphan_amendment", "total_mismatch"],
    )
    # Notices take no part.
    assert s["0000225602-22-000012"] == (None, None, None, [])

    amends = db.scalar(select(Filing.amends_filing_id).where(Filing.accession == CRCM[2]))
    assert amends == db.scalar(select(Filing.id).where(Filing.accession == CRCM[1]))


@pytest.mark.parametrize("order", ["reverse", "amendments_first", "shuffled", "one_by_one"])
def test_arrival_order_gives_the_same_result(db: Session, order: str) -> None:
    filings = filings_of(FORM13F_2026)
    nested = db.begin_nested()
    load_filings(db, filings)
    expected = state(db)
    nested.rollback()
    if order == "reverse":
        load_filings(db, list(reversed(filings)))
    elif order == "amendments_first":
        load_filings(db, sorted(filings, key=lambda f: not f.is_amendment))
    elif order == "shuffled":
        load_filings(db, random.Random(7).sample(filings, len(filings)))
    else:
        for f in sorted(filings, key=lambda f: f.accession, reverse=True):
            load_filings(db, [f])
    assert state(db) == expected


def test_loading_again_changes_nothing(db: Session) -> None:
    filings = filings_of(FORM13F_2026)
    load_filings(db, filings)
    before = (state(db), count(db, Holding13F))
    again = load_filings(db, filings_of(FORM13F_2026))
    assert (again.inserted, again.replaced, again.skipped, again.rows) == (0, 0, 12, 0)
    assert (state(db), count(db, Holding13F)) == before


def test_xml_replaces_data_set_rows_in_place(db: Session) -> None:
    load_filings(db, filings_of(FORM13F_2026))
    before = state(db)
    filing_id = db.scalar(select(Filing.id).where(Filing.accession == CRCM[2]))
    xml = parse_13f_submission(form13f_submission(CRCM[2]))
    result = load_filings(db, [xml], raw_document_ids={CRCM[2]: None})
    assert (result.inserted, result.replaced, result.rows) == (0, 1, 14)
    filing = db.get(Filing, filing_id)
    db.refresh(filing)
    assert (filing.dataset, filing.accepted_at is not None) == ("edgar", True)
    assert count(db, Holding13F, Holding13F.filing_id == filing_id) == 14
    assert state(db) == before
    # ... and the data set never replaces XML.
    again = load_filings(db, filings_of(FORM13F_2026))
    assert again.replaced == 0
    db.refresh(filing)
    assert filing.dataset == "edgar"


def test_conformed_names_update_the_manager(db: Session) -> None:
    load_filings(db, filings_of(FORM13F_2026))
    manager = db.scalar(select(Filer).where(Filer.cik == "0001687444"))
    renamed = replace(
        parse_13f_submission(form13f_submission("0000919574-26-005428")),
        manager_name="KITE LAKE CAPITAL MANAGEMENT (UK) LLP",
    )
    load_filings(db, [renamed])
    db.refresh(manager)
    assert manager.name == "KITE LAKE CAPITAL MANAGEMENT (UK) LLP"
    # A data set filing (cover page name, as typed) doesn't rename an existing manager.
    typed = replace(
        filings_of(FORM13F_2026)[0],
        accession="0000000000-26-000001",
        manager_cik="0001687444",
        manager_name="kite lake",
    )
    load_filings(db, [typed])
    db.refresh(manager)
    assert manager.name == "KITE LAKE CAPITAL MANAGEMENT (UK) LLP"


def test_continuations_append_rows(db: Session) -> None:
    kite = next(f for f in filings_of(FORM13F_2026) if f.accession == "0000919574-26-005428")
    head = replace(kite, holdings=kite.holdings[:10])
    tail = replace(kite, holdings=kite.holdings[10:], continuation=True)
    known: dict[str, int] = {}
    load_filings(db, [head], known=known)
    result = load_filings(db, [tail], known=known)
    assert (result.continued, result.rows) == (1, 6)
    f13 = db.get(Filing13F, known[kite.accession])
    db.refresh(f13)
    assert (f13.row_count, f13.value_sum, f13.flags) == (16, 289935162, [])
    # A continuation of a filing not loaded in this pass is dropped.
    assert load_filings(db, [tail]).continuation_skipped == 1


def test_loads_mark_quarters_dirty(db: Session) -> None:
    load_filings(db, filings_of(FORM13F_2022))
    quarters = set(db.scalars(select(Quarter13F.quarter).where(Quarter13F.dirty_at.is_not(None))))
    assert quarters == {
        date(2022, 3, 31),
        date(2022, 6, 30),
        date(2022, 9, 30),
        date(2022, 12, 31),
    }
