from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carney.archive import RawArchive
from carney.db.models import Filer, Filing, FilingOwner, InsiderTxn, Issuer, IssuerTicker
from carney.sources.sec.ownership.bulk import read_dataset
from carney.sources.sec.ownership.loader import filer_kind, load_filings, refresh_issuer_tickers
from carney.sources.sec.ownership.model import OwnershipFiling
from carney.sources.sec.ownership.xml_parser import parse_ownership_submission
from tests.support import DATASET_SUBSET, make_filing, submission, submission_accessions

pytestmark = pytest.mark.db

WOODWARD = "0000950170-24-127503"
TWO_OWNERS = "0001104659-24-119724"


def xml_filings() -> list[OwnershipFiling]:
    return [parse_ownership_submission(submission(a)) for a in submission_accessions()]


def get_filing(db: Session, accession: str) -> Filing:
    return db.execute(select(Filing).where(Filing.accession == accession)).scalar_one()


def count(db: Session, model: type, *where) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def test_loads_xml_filings(db: Session) -> None:
    filings = xml_filings()
    result = load_filings(db, filings)
    assert (result.inserted, result.replaced, result.skipped) == (11, 0, 0)
    assert result.rows == sum(len(f.rows) for f in filings)
    assert count(db, InsiderTxn) == result.rows
    assert set(result.filing_ids) == set(submission_accessions())

    f = get_filing(db, WOODWARD)
    assert (f.form_type, f.filed_date, f.public_date) == (
        "4",
        date(2024, 11, 15),
        date(2024, 11, 15),
    )
    assert f.accepted_at is not None
    assert f.dataset == "edgar"
    assert f.parser_version == "ownership-1"
    assert f.url.endswith("/108312/000095017024127503/0000950170-24-127503-index.htm")
    assert f.extra["aff10b5one"] is True
    assert "10b5-1" in f.extra["footnotes"]["F1"]
    assert f.superseded_by_id is None

    issuer = db.execute(select(Issuer).where(Issuer.cik == "0000108312")).scalar_one()
    assert (issuer.name, issuer.ticker, issuer.sic) == ("Woodward, Inc.", "WWD", "3620")
    assert count(db, Issuer) == 10  # two Form 5s share an issuer
    txns = db.execute(
        select(InsiderTxn).where(InsiderTxn.filing_id == f.id).order_by(InsiderTxn.seq)
    ).scalars()
    sale = next(t for t in txns if t.txn_code == "S")
    assert (sale.trade_type, sale.is_10b5_1, sale.plan_basis) == (
        "open_market_sell",
        True,
        "footnote",
    )
    assert (sale.shares, sale.price, sale.value) == (
        Decimal(6193),
        Decimal("174.96"),
        Decimal("1083527.28"),
    )
    assert sale.issuer_id == issuer.id
    assert sale.public_date == date(2024, 11, 15)
    assert sale.footnote_ids == ["F1", "F2"]
    assert sale.flags == []


def test_reloading_changes_nothing(db: Session) -> None:
    load_filings(db, xml_filings())
    before = (count(db, Filing), count(db, InsiderTxn), count(db, FilingOwner))
    again = load_filings(db, xml_filings())
    assert (again.inserted, again.replaced, again.skipped, again.rows) == (0, 0, 11, 0)
    assert (count(db, Filing), count(db, InsiderTxn), count(db, FilingOwner)) == before


def test_xml_upgrades_bulk_rows_in_place(db: Session) -> None:
    bulk = load_filings(db, read_dataset(DATASET_SUBSET))
    assert bulk.inserted == 13
    original = get_filing(db, WOODWARD)
    original_id = original.id
    assert (original.dataset, original.accepted_at) == ("sec-form345", None)
    bulk_issuer = db.execute(select(Issuer).where(Issuer.cik == "0000108312")).scalar_one()
    assert bulk_issuer.sic is None

    upgrade = load_filings(db, xml_filings())
    assert (upgrade.inserted, upgrade.replaced, upgrade.skipped) == (0, 11, 0)
    db.expire_all()
    replaced = get_filing(db, WOODWARD)
    assert replaced.id == original_id
    assert replaced.dataset == "edgar"
    assert replaced.accepted_at is not None
    assert count(db, InsiderTxn, InsiderTxn.filing_id == original_id) == 5
    assert count(db, Filing) == 13
    issuer = db.execute(select(Issuer).where(Issuer.cik == "0000108312")).scalar_one()
    assert issuer.sic == "3620"
    # Full-precision XML numbers replace the data set's rounded ones.
    blend = get_filing(db, "0001415889-24-026943")
    price = db.scalar(select(InsiderTxn.price).where(InsiderTxn.filing_id == blend.id))
    assert price == Decimal("4.3956")


def test_bulk_never_downgrades_xml(db: Session) -> None:
    load_filings(db, xml_filings())
    result = load_filings(db, read_dataset(DATASET_SUBSET))
    assert (result.inserted, result.replaced, result.skipped) == (2, 0, 11)
    assert get_filing(db, WOODWARD).dataset == "edgar"


def test_several_owners_share_one_set_of_transactions(db: Session) -> None:
    """F4-5: a filing by two owners stores its transactions once, linked to both owners."""
    [parsed] = [f for f in xml_filings() if f.accession == TWO_OWNERS]
    load_filings(db, [parsed])
    f = get_filing(db, TWO_OWNERS)
    owners = db.execute(
        select(Filer.name, Filer.kind, FilingOwner.is_ten_percent_owner)
        .join(FilingOwner, FilingOwner.filer_id == Filer.id)
        .where(FilingOwner.filing_id == f.id)
        .order_by(Filer.name)
    ).all()
    assert owners == [
        ("Eagle Point Credit Management LLC", "entity", True),
        ("Eagle Point DIF GP I LLC", "entity", True),
    ]
    assert count(db, InsiderTxn, InsiderTxn.filing_id == f.id) == len(parsed.rows) == 4
    total = db.scalar(select(func.sum(InsiderTxn.value)).where(InsiderTxn.filing_id == f.id))
    assert total == sum(r.value for r in parsed.rows if r.value is not None)


def test_flagged_prices_are_stored_without_value(db: Session) -> None:
    f = make_filing("0000000000-24-000001", shares="23540000", price="23540000")
    load_filings(db, [f])
    txn = db.execute(select(InsiderTxn)).scalar_one()
    assert (txn.flags, txn.value, txn.price) == (
        ["price_equals_shares"],
        None,
        Decimal(23540000),
    )


def test_duplicate_owner_entries_are_merged(db: Session) -> None:
    f = make_filing("0000000000-24-000001", owners=("0000000101", "0000000101"))
    load_filings(db, [f])
    filing = get_filing(db, f.accession)
    assert count(db, FilingOwner, FilingOwner.filing_id == filing.id) == 1


def test_records_raw_document(db: Session, tmp_path: Path) -> None:
    doc = RawArchive(tmp_path).put(db, source="sec", url="https://www.sec.gov/x", content=b"x")
    f = make_filing("0000000000-24-000001")
    load_filings(db, [f], raw_document_ids={f.accession: doc.id})
    assert get_filing(db, f.accession).raw_document_id == doc.id


def state(db: Session, accession: str) -> tuple[str | None, str | None]:
    """(accession amended, accession superseding) for a filing."""
    f = get_filing(db, accession)
    db.refresh(f)
    amends = db.get(Filing, f.amends_filing_id) if f.amends_filing_id else None
    newer = db.get(Filing, f.superseded_by_id) if f.superseded_by_id else None
    return (amends.accession if amends else None, newer.accession if newer else None)


ORIG = date(2024, 11, 7)


def test_amendment_supersedes_original(db: Session) -> None:
    load_filings(db, [make_filing("0000000000-24-000001", filed=ORIG)])
    load_filings(
        db,
        [make_filing("0000000000-24-000002", form_type="4/A", filed=date(2024, 11, 15), orig=ORIG)],
    )
    assert state(db, "0000000000-24-000001") == (None, "0000000000-24-000002")
    assert state(db, "0000000000-24-000002") == ("0000000000-24-000001", None)


def test_amendment_loaded_before_its_original(db: Session) -> None:
    load_filings(
        db,
        [make_filing("0000000000-24-000002", form_type="4/A", filed=date(2024, 11, 15), orig=ORIG)],
    )
    assert state(db, "0000000000-24-000002") == (None, None)  # nothing to link yet
    load_filings(db, [make_filing("0000000000-24-000001", filed=ORIG)])
    assert state(db, "0000000000-24-000002") == ("0000000000-24-000001", None)
    assert state(db, "0000000000-24-000001") == (None, "0000000000-24-000002")


def test_latest_of_several_amendments_wins(db: Session) -> None:
    load_filings(
        db,
        [
            make_filing("0000000000-24-000001", filed=ORIG),
            make_filing(
                "0000000000-24-000002", form_type="4/A", filed=date(2024, 11, 8), orig=ORIG
            ),
        ],
    )
    load_filings(
        db,
        [make_filing("0000000000-24-000003", form_type="4/A", filed=date(2024, 11, 20), orig=ORIG)],
    )
    assert state(db, "0000000000-24-000001") == (None, "0000000000-24-000003")
    assert state(db, "0000000000-24-000002") == ("0000000000-24-000001", "0000000000-24-000003")
    assert state(db, "0000000000-24-000003") == ("0000000000-24-000001", None)
    current = db.scalars(select(Filing.accession).where(Filing.superseded_by_id.is_(None))).all()
    assert current == ["0000000000-24-000003"]


def test_amendment_needs_a_shared_owner_and_same_form(db: Session) -> None:
    load_filings(
        db,
        [
            make_filing("0000000000-24-000001", filed=ORIG, owners=("0000000201",)),
            make_filing("0000000000-24-000002", form_type="3", filed=ORIG),
            make_filing(
                "0000000000-24-000003", form_type="4/A", filed=date(2024, 11, 15), orig=ORIG
            ),
        ],
    )
    assert state(db, "0000000000-24-000003") == (None, None)
    assert state(db, "0000000000-24-000001") == (None, None)


def test_amendment_without_original_date_links_to_latest_prior_filing(db: Session) -> None:
    load_filings(
        db,
        [
            make_filing("0000000000-24-000001", filed=date(2024, 10, 1)),
            make_filing("0000000000-24-000002", filed=date(2024, 11, 1)),
            make_filing("0000000000-24-000003", filed=date(2024, 12, 1)),
            make_filing("0000000000-24-000004", form_type="4/A", filed=date(2024, 11, 15)),
        ],
    )
    assert state(db, "0000000000-24-000004") == ("0000000000-24-000002", None)
    assert state(db, "0000000000-24-000003") == (None, None)


def test_older_filings_do_not_rename_entities(db: Session) -> None:
    load_filings(
        db,
        [make_filing("0000000000-24-000002", filed=date(2024, 6, 1), issuer_name="New Name Inc")],
    )
    load_filings(
        db,
        [
            make_filing(
                "0000000000-24-000001",
                filed=date(2024, 1, 2),
                issuer_name="Old Name Inc",
                owner_name="Old Owner Name",
            )
        ],
    )
    issuer = db.execute(select(Issuer).where(Issuer.cik == "0000000001")).scalar_one()
    db.refresh(issuer)
    assert (issuer.name, issuer.name_as_of) == ("New Name Inc", date(2024, 6, 1))
    filer = db.execute(select(Filer).where(Filer.cik == "0000000101")).scalar_one()
    db.refresh(filer)
    assert filer.name == "Doe Jane"
    load_filings(
        db,
        [make_filing("0000000000-24-000003", filed=date(2024, 9, 1), issuer_name="Newest Inc")],
    )
    db.refresh(issuer)
    assert issuer.name == "Newest Inc"


def test_ticker_history(db: Session) -> None:
    load_filings(
        db,
        [
            make_filing("0000000000-24-000001", filed=date(2024, 1, 2), ticker="OLD"),
            make_filing("0000000000-24-000002", filed=date(2024, 3, 1), ticker="OLD"),
            make_filing("0000000000-24-000003", filed=date(2024, 6, 1), ticker="NEW"),
        ],
    )
    issuer = db.execute(select(Issuer).where(Issuer.cik == "0000000001")).scalar_one()
    db.refresh(issuer)
    assert issuer.ticker == "NEW"
    history = db.execute(
        select(IssuerTicker.ticker, IssuerTicker.first_seen, IssuerTicker.last_seen)
        .where(IssuerTicker.issuer_id == issuer.id)
        .order_by(IssuerTicker.first_seen)
    ).all()
    assert history == [
        ("OLD", date(2024, 1, 2), date(2024, 3, 1)),
        ("NEW", date(2024, 6, 1), date(2024, 6, 1)),
    ]
    # A late-arriving old filing doesn't bring the old ticker back.
    load_filings(db, [make_filing("0000000000-24-000004", filed=date(2024, 2, 1), ticker="OLD")])
    db.refresh(issuer)
    assert issuer.ticker == "NEW"
    # A manual mapping wins over everything reported.
    db.add(
        IssuerTicker(
            issuer_id=issuer.id,
            ticker="MAN",
            source="manual",
            first_seen=date(2024, 1, 1),
            last_seen=date(2024, 1, 1),
        )
    )
    db.flush()
    refresh_issuer_tickers(db, [issuer.id])
    db.refresh(issuer)
    assert issuer.ticker == "MAN"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Cromwell Thomas G", "person"),
        ("Eagle Point Credit Management LLC", "entity"),
        ("Green Thumb Industries Inc.", "entity"),
        ("RSLGH, LLC", "entity"),
        ("BERKSHIRE HATHAWAY INC", "entity"),
        ("Vanguard Group Inc", "entity"),
        ("Smith Family Trust", "entity"),
        ("Coco Jane", "person"),  # "Co" only counts as a whole word
    ],
)
def test_filer_kind(name: str, kind: str) -> None:
    assert filer_kind(name) == kind
