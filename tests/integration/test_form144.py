"""Form 144 notices: loading, amendments, matching to the Form 4 sales that followed (144-2), and
the pipelines against a fake SEC."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.config import Settings
from carney.db.models import Filer, Filing, InsiderTxn, Notice144, Notice144Match, ParseError
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.net.sec import SecClient
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.edgar import daily_index_url, submission_url
from carney.sources.sec.feed import current_feed_url
from carney.sources.sec.form144 import ingest as form144
from carney.sources.sec.form144.loader import load_notice
from carney.sources.sec.form144.matching import match_status, matched_shares
from carney.sources.sec.form144.model import Notice144 as ParsedNotice
from carney.sources.sec.form144.model import SaleLine
from carney.sources.sec.form144.parser import parse_form144_submission
from carney.sources.sec.ownership.loader import load_filings
from tests.integration.test_sec_pipeline import FakeSec, NoLimit, feed, index
from tests.support import VALID_UA, form144_submission, make_filing

pytestmark = pytest.mark.db

MALEH = "0001379160-26-000049"  # 144, seller 1379160, issuer 1053706 (CRA International)
AMENDED = "0001961665-23-000012"  # 144/A of 0001961665-23-000011
TODAY = date(2026, 11, 18)
ISSUER = "0000000001"  # make_filing's issuer
SELLER = "0000000101"  # make_filing's first owner, "Doe Jane"
DAY = date(2025, 3, 3)


def notice(
    accession: str,
    *,
    shares: str | None = "1000",
    filed: date = DAY,
    sale: date | None = DAY,
    seller_cik: str | None = SELLER,
    seller_name: str = "Jane Doe",
    form: str = "144",
    previous: str | None = None,
) -> ParsedNotice:
    return ParsedNotice(
        accession=accession,
        form_type=form,
        filed_date=filed,
        accepted_at=datetime(filed.year, filed.month, filed.day, 16, 0, tzinfo=UTC),
        issuer_cik=ISSUER,
        issuer_name="Test Co",
        seller_name=seller_name,
        seller_cik=seller_cik,
        relationships=["Officer"],
        lines=[
            SaleLine(
                class_title="Common",
                broker="Broker LLC",
                shares=None if shares is None else Decimal(shares),
                value=Decimal(10_000),
                outstanding=None,
                approx_sale_date=sale,
                exchange="NASDAQ",
            )
        ],
        previous_accession=previous,
    )


def sale(accession: str, day: date, shares: str = "600", code: str = "S", **kw):
    return make_filing(accession, filed=day, codes=(code,), shares=shares, **kw)


def matches(session: Session) -> list[tuple[str, str, Decimal]]:
    """(notice accession, method, shares) for each link, by sale date."""
    return [
        tuple(row)
        for row in session.execute(
            select(Filing.accession, Notice144Match.method, Notice144Match.shares)
            .join(Notice144Match, Notice144Match.notice_filing_id == Filing.id)
            .join(InsiderTxn, InsiderTxn.id == Notice144Match.txn_id)
            .order_by(InsiderTxn.txn_date, Filing.accession)
        )
    ]


def statuses(session: Session, today: date = TODAY) -> dict[str, str]:
    return dict(
        session.execute(
            select(Filing.accession, match_status(matched_shares(), today)).join(
                Notice144, Notice144.filing_id == Filing.id
            )
        ).all()
    )


def test_load_a_real_notice(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        n = parse_form144_submission(form144_submission(MALEH))
        assert load_notice(session, n, raw_document_id=None) == 1
        assert load_notice(session, n, raw_document_id=None) == 0
        session.commit()
        filing, row = session.execute(
            select(Filing, Notice144).join(Notice144, Notice144.filing_id == Filing.id)
        ).one()
        seller = session.get(Filer, row.seller_filer_id)
    assert (filing.form_type, filing.public_date, filing.superseded_by_id) == (
        "144",
        date(2026, 11, 17),
        None,
    )
    assert filing.url
    assert filing.url.endswith(f"{MALEH}-index.htm")
    assert seller.cik == "0001379160"
    assert (row.seller_name, row.relationships) == ("Paul A. Maleh", ["Officer", "Director"])
    assert (row.shares, row.value, row.broker) == (
        Decimal("7500.0000"),
        Decimal("1544271.75"),
        "Robert W. Baird",
    )
    assert (row.window_start, row.window_end) == (date(2026, 11, 12), date(2027, 2, 15))
    assert row.plan_adoption_date == date(2025, 11, 19)
    assert len(row.lines) == 1


def test_an_amendment_supersedes_its_notice(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        load_notice(session, notice("N-1"), raw_document_id=None)
        # A sale before the amendment: it counts against the amendment, the current notice.
        load_filings(session, [sale("F-1", DAY + timedelta(days=1))])
        load_notice(
            session,
            notice("N-2", form="144/A", filed=DAY + timedelta(days=1), previous="N-1"),
            raw_document_id=None,
        )
        session.commit()
        original = session.scalars(select(Filing).where(Filing.accession == "N-1")).one()
        amendment = session.scalars(select(Filing).where(Filing.accession == "N-2")).one()
        assert (original.superseded_by_id, amendment.amends_filing_id) == (
            amendment.id,
            original.id,
        )
        assert matches(session) == [("N-2", "cik", Decimal("600.0000"))]


def test_an_amendment_without_a_reference_amends_the_sellers_last_notice(
    clean_db: Engine,
) -> None:
    with Session(clean_db) as session:
        load_notice(session, notice("N-1", filed=DAY - timedelta(days=30)), raw_document_id=None)
        load_notice(session, notice("N-2"), raw_document_id=None)
        load_notice(session, notice("O-1", seller_cik="0000000999"), raw_document_id=None)
        load_notice(
            session,
            notice("N-3", form="144/A", filed=DAY + timedelta(days=2)),
            raw_document_id=None,
        )
        session.commit()
        amended = Filing.__table__.alias("amended")
        assert (
            session.execute(
                select(amended.c.accession)
                .select_from(Filing)
                .join(amended, amended.c.id == Filing.amends_filing_id)
                .where(Filing.accession == "N-3")
            ).scalar_one()
            == "N-2"
        )


def test_sales_in_the_window_are_matched_up_to_the_notice(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        load_notice(session, notice("N-1"), raw_document_id=None)
        load_filings(
            session,
            [
                # Too early: more than 5 days before the notice.
                sale("F-0", DAY - timedelta(days=6)),
                # A purchase is not a sale.
                sale("F-1", DAY, code="P"),
                sale("F-2", DAY + timedelta(days=1)),
                # Partly: only 400 of 500 shares remain.
                sale("F-3", DAY + timedelta(days=30), shares="500"),
                # The notice is used up.
                sale("F-4", DAY + timedelta(days=31)),
                # Another seller.
                sale("F-5", DAY + timedelta(days=2), owners=("0000000555",), owner_name="Roe Rick"),
            ],
        )
        session.commit()
        assert matches(session) == [
            ("N-1", "cik", Decimal("600.0000")),
            ("N-1", "cik", Decimal("400.0000")),
        ]
        assert statuses(session) == {"N-1": "matched"}


def test_each_sale_counts_once_against_the_earliest_notice(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        load_notice(session, notice("N-1", shares="500"), raw_document_id=None)
        load_notice(
            session, notice("N-2", filed=DAY + timedelta(days=10), sale=None), raw_document_id=None
        )
        load_filings(
            session,
            [sale("F-1", DAY + timedelta(days=1)), sale("F-2", DAY + timedelta(days=12))],
        )
        session.commit()
        # F-1 uses up N-1; F-2 falls in both windows but N-1 has nothing left.
        assert matches(session) == [
            ("N-1", "cik", Decimal("500.0000")),
            ("N-2", "cik", Decimal("600.0000")),
        ]
        assert statuses(session) == {"N-1": "matched", "N-2": "partial"}


def test_status_follows_the_window(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        load_notice(session, notice("N-1"), raw_document_id=None)
        session.commit()
        assert statuses(session, DAY + timedelta(days=90)) == {"N-1": "open"}
        assert statuses(session, DAY + timedelta(days=91)) == {"N-1": "expired"}
        load_filings(session, [sale("F-1", DAY + timedelta(days=89), shares="100")])
        session.commit()
        assert statuses(session, DAY + timedelta(days=91)) == {"N-1": "partial"}


def test_a_seller_without_form_4s_by_cik_is_matched_by_name(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        # The seller's CIK on the notice is not the one on their Form 4s.
        load_notice(session, notice("N-1", seller_cik="0000000777"), raw_document_id=None)
        load_notice(
            session,
            notice("N-2", seller_cik=None, seller_name="Rick Roe", filed=DAY + timedelta(days=1)),
            raw_document_id=None,
        )
        load_filings(
            session,
            [
                sale("F-1", DAY + timedelta(days=3)),
                sale("F-2", DAY + timedelta(days=4), owners=("0000000555",), owner_name="Doe John"),
            ],
        )
        session.commit()
        assert matches(session) == [("N-1", "name", Decimal("600.0000"))]


def test_form_4s_loaded_later_are_matched(clean_db: Engine) -> None:
    """Matching runs again when either side is loaded, so a Form 4 filed after the notice (the
    usual order) links to it."""
    with Session(clean_db) as session:
        load_filings(session, [sale("F-0", DAY - timedelta(days=40))])
        load_notice(session, notice("N-1"), raw_document_id=None)
        session.commit()
        assert matches(session) == []
        load_filings(session, [sale("F-1", DAY + timedelta(days=2))])
        session.commit()
        assert matches(session) == [("N-1", "cik", Decimal("600.0000"))]


# --- pipelines -------------------------------------------------------------------------------


@pytest.fixture
def fake() -> FakeSec:
    return FakeSec()


@pytest.fixture
def ctx(clean_db: Engine, fake: FakeSec, tmp_path: Path) -> Iterator[SecContext]:
    settings = Settings(
        _env_file=None,
        general={"data_dir": tmp_path / "data", "start_date": "2020-01-01"},
        sec={"user_agent": VALID_UA},
    )
    client = SecClient(
        VALID_UA,
        NoLimit(),
        transport=httpx.MockTransport(fake),
        max_attempts=1,
        sleep=lambda s: None,
    )
    with open_sec(settings, clean_db, client=client) as context:
        context.today_override = TODAY
        yield context


def run_for(ctx: SecContext, kind: str = "test"):
    return start_run(ctx.engine, source=form144.SOURCE, kind=kind, triggered_by="test")


def loaded(ctx: SecContext) -> set[str]:
    with ctx.sessions() as session:
        return set(
            session.scalars(
                select(Filing.accession).join(Notice144, Notice144.filing_id == Filing.id)
            )
        )


def test_hourly_reads_the_feed(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("144", start=0)] = feed(
        (MALEH, "144", "1053706", "2026-11-17"),
        ("0000000000-26-000001", "4", "1053706", "2026-11-17"),
    )
    fake.routes[submission_url("1053706", MALEH)] = form144_submission(MALEH)
    with run_for(ctx, "hourly") as run:
        form144.hourly(ctx, run)
    assert loaded(ctx) == {MALEH}


def test_backfill_starts_with_electronic_filing(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[daily_index_url(date(2023, 6, 14))] = index(
        f"1026655|CORE MOLDING TECHNOLOGIES INC|144/A|20230614|edgar/data/1026655/{AMENDED}.txt",
        "1026655|CORE MOLDING TECHNOLOGIES INC|4|20230614|edgar/data/1026655/0000000000-23-000001.txt",
    )
    fake.routes[submission_url("1026655", AMENDED)] = form144_submission(AMENDED)
    with run_for(ctx, "backfill") as run:
        form144.backfill(ctx, run, start=date(2023, 6, 14), end=date(2023, 6, 15))
    assert loaded(ctx) == {AMENDED}
    with ctx.sessions() as session:
        assert get_state(session, form144.SOURCE, "coverage") == {"from": "2023-06-14"}
        assert form144.is_bootstrapped(session)
    assert form144.earliest(ctx) == date(2023, 4, 13)


def test_parse_failures_are_recorded_under_144(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("144", start=0)] = feed((MALEH, "144", "1053706", "2026-11-17"))
    fake.routes[submission_url("1053706", MALEH)] = b"<SEC-DOCUMENT>\nbroken\n</SEC-DOCUMENT>\n"
    with run_for(ctx, "hourly") as run:
        form144.hourly(ctx, run)
    assert run.stats["parse_failed"] == 1
    with ctx.sessions() as session:
        error = session.scalars(select(ParseError)).one()
    assert (error.source, error.document_key, error.stage) == (form144.SOURCE, MALEH, "parse")
