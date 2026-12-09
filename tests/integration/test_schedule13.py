"""Schedules 13D and 13G: loading, each holder's chain of filings about a company (13D-3), and
the pipelines against a fake SEC."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from carney.config import Settings
from carney.db.models import Filer, Filing, Issuer, ParseError, Stake13DG, Stake13DGPerson
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.net.sec import SecClient
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.edgar import daily_index_url, submission_url
from carney.sources.sec.feed import current_feed_url
from carney.sources.sec.schedule13 import ingest as schedule13
from carney.sources.sec.schedule13.loader import load_stake
from carney.sources.sec.schedule13.model import HIGH, XML, StakeFiling, StakePerson
from carney.sources.sec.schedule13.parser import parse_schedule13_submission
from tests.integration.test_sec_pipeline import FakeSec, NoLimit, feed, index
from tests.support import VALID_UA, schedule13_submission

pytestmark = pytest.mark.db

ACTIVIST = "0001104659-26-129222"  # SCHEDULE 13D, filer 1844136, issuer 1849221, 2026-11-17
PASSIVE = "0001076809-26-000176"  # SCHEDULE 13G, filer 1076809, issuer 2099093
LEGACY = "0001493152-23-021258"  # SC 13D/A no. 17, filed 2023
TODAY = date(2026, 11, 18)


def stake(
    accession: str,
    form: str,
    filed: date,
    *,
    percent: str,
    previous: str | None = None,
    filer: str = "0000000111",
) -> StakeFiling:
    return StakeFiling(
        accession=accession,
        form_type=form,
        filed_date=filed,
        accepted_at=datetime(filed.year, filed.month, filed.day, 21, 0, tzinfo=UTC),
        issuer_cik="0000000222",
        issuer_name="Target Corp",
        filer_cik=filer,
        filer_name="Raider Capital LP",
        method=XML,
        confidence=HIGH,
        cusip="87612E106",
        previous_accession=previous,
        persons=[
            StakePerson(
                row_no=1, name="Raider Capital LP", shares=Decimal(1000), percent=Decimal(percent)
            )
        ],
    )


def chain(session: Session) -> list[tuple[str, int, str | None, str]]:
    """(accession, seq, amended accession, schedule) in chain order."""
    amended = Filing.__table__.alias("amended")
    return [
        tuple(row)
        for row in session.execute(
            select(Filing.accession, Stake13DG.seq, amended.c.accession, Stake13DG.schedule)
            .join(Stake13DG, Stake13DG.filing_id == Filing.id)
            .outerjoin(amended, amended.c.id == Filing.amends_filing_id)
            .order_by(Stake13DG.chain_key, Stake13DG.seq)
        )
    ]


def test_load_a_real_13d(clean_db: Engine) -> None:
    with Session(clean_db) as session:
        f = parse_schedule13_submission(schedule13_submission(ACTIVIST))
        assert load_stake(session, f, raw_document_id=None) == 1
        # Loading again changes nothing.
        assert load_stake(session, f, raw_document_id=None) == 0
        session.commit()
        filing, s = session.execute(
            select(Filing, Stake13DG).join(Stake13DG, Stake13DG.filing_id == Filing.id)
        ).one()
        issuer = session.get(Issuer, s.issuer_id)
        filer = session.get(Filer, s.filer_id)
    assert (filing.form_type, filing.public_date, filing.superseded_by_id) == (
        "SCHEDULE 13D",
        f.filed_date,
        None,
    )
    assert filing.url
    assert filing.url.endswith(f"{ACTIVIST}-index.htm")
    assert (issuer.cik, filer.cik) == ("0001849221", "0001844136")
    assert (s.schedule, s.cusip, s.shares, s.percent) == (
        "13D",
        "713715100",
        Decimal("5267050.0000"),
        Decimal("9.9000"),
    )
    assert (s.method, s.confidence, s.seq, s.chain_key) == (
        "xml",
        "high",
        1,
        "0001844136:0001849221",
    )
    assert s.purpose


def test_a_holders_chain(clean_db: Engine) -> None:
    """A 13G, an amendment, then a switch to a 13D and its amendment: one chain, in order, each
    amendment pointing at what it amends, and nothing superseded (amendments are history)."""
    day = date(2025, 1, 10)
    filings = [
        stake("A-1", "SCHEDULE 13G", day, percent="5.1"),
        stake("A-2", "SCHEDULE 13G/A", day + timedelta(days=40), percent="6.0"),
        stake("A-3", "SCHEDULE 13D", day + timedelta(days=60), percent="7.5"),
        # Names the 13D it amends.
        stake("A-4", "SCHEDULE 13D/A", day + timedelta(days=90), percent="9.0", previous="A-3"),
        # Another holder of the same company: its own chain.
        stake("B-1", "SCHEDULE 13G", day, percent="5.0", filer="0000000333"),
    ]
    with Session(clean_db) as session:
        # Out of order: the chain is ordered by public date, whatever the load order.
        for f in (filings[3], filings[0], filings[2], filings[4], filings[1]):
            load_stake(session, f, raw_document_id=None)
        session.commit()
        assert chain(session) == [
            ("A-1", 1, None, "13G"),
            ("A-2", 2, "A-1", "13G"),
            ("A-3", 3, None, "13D"),
            ("A-4", 4, "A-3", "13D"),
            ("B-1", 1, None, "13G"),
        ]
        assert session.scalar(select(Filing.id).where(Filing.superseded_by_id.is_not(None))) is None
        # Reparsing replaces in place, and an amendment found to belong to another holder
        # leaves the first chain renumbered.
        load_stake(
            session,
            replace(filings[1], filer_cik="0000000333"),
            raw_document_id=None,
            replace=True,
        )
        session.commit()
        assert chain(session) == [
            ("A-1", 1, None, "13G"),
            ("A-3", 2, None, "13D"),
            ("A-4", 3, "A-3", "13D"),
            ("B-1", 1, None, "13G"),
            ("A-2", 2, "B-1", "13G"),
        ]


def test_unreadable_numbers_are_left_out(clean_db: Engine) -> None:
    f = stake("C-1", "SC 13D", date(2023, 5, 1), percent="5")
    f.persons = [StakePerson(row_no=1, name="X", shares=Decimal("1e25"), percent=Decimal(250))]
    with Session(clean_db) as session:
        load_stake(session, f, raw_document_id=None)
        session.commit()
        s = session.scalars(select(Stake13DG)).one()
        p = session.scalars(select(Stake13DGPerson)).one()
    assert (s.shares, s.percent, p.shares, p.percent) == (None, None, None, None)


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
    return start_run(ctx.engine, source=schedule13.SOURCE, kind=kind, triggered_by="test")


def loaded(ctx: SecContext) -> set[str]:
    with ctx.sessions() as session:
        return set(
            session.scalars(
                select(Filing.accession).join(Stake13DG, Stake13DG.filing_id == Filing.id)
            )
        )


def test_hourly_reads_the_feed(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("SCHEDULE 13D", start=0)] = feed(
        (ACTIVIST, "SCHEDULE 13D", "1849221", "2026-11-17")
    )
    fake.routes[current_feed_url("SCHEDULE 13G", start=0)] = feed(
        (PASSIVE, "SCHEDULE 13G", "2099093", "2026-11-17"),
        # Not a schedule: ignored.
        ("0000000000-26-000001", "4", "2099093", "2026-11-17"),
    )
    fake.routes[submission_url("1849221", ACTIVIST)] = schedule13_submission(ACTIVIST)
    fake.routes[submission_url("2099093", PASSIVE)] = schedule13_submission(PASSIVE)
    with run_for(ctx, "hourly") as run:
        schedule13.hourly(ctx, run)
    assert loaded(ctx) == {ACTIVIST, PASSIVE}


def test_backfill_reads_daily_indexes(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[daily_index_url(date(2023, 6, 1))] = index(
        f"1069394|FIRST KEYSTONE FINANCIAL INC|SC 13D/A|20230601|edgar/data/1069394/{LEGACY}.txt",
        "1069394|FIRST KEYSTONE FINANCIAL INC|4|20230601|edgar/data/1069394/0000000000-23-000001.txt",
    )
    fake.routes[submission_url("1069394", LEGACY)] = schedule13_submission(LEGACY)
    with run_for(ctx, "backfill") as run:
        schedule13.backfill(ctx, run, start=date(2023, 6, 1), end=date(2023, 6, 2))
    assert loaded(ctx) == {LEGACY}
    with ctx.sessions() as session:
        assert get_state(session, schedule13.SOURCE, "coverage") == {"from": "2023-06-01"}
        assert schedule13.is_bootstrapped(session)
        s = session.scalars(select(Stake13DG)).one()
    assert (s.method, s.amendment_no, s.percent) == ("text", 17, Decimal("36.0000"))


def test_parse_failures_are_recorded_under_13dg(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("SCHEDULE 13D", start=0)] = feed(
        (ACTIVIST, "SCHEDULE 13D", "1849221", "2026-11-17")
    )
    fake.routes[submission_url("1849221", ACTIVIST)] = b"<SEC-DOCUMENT>\nbroken\n</SEC-DOCUMENT>\n"
    with run_for(ctx, "hourly") as run:
        schedule13.hourly(ctx, run)
    assert run.stats["parse_failed"] == 1
    with ctx.sessions() as session:
        error = session.scalars(select(ParseError)).one()
    assert (error.source, error.document_key, error.stage) == (schedule13.SOURCE, ACTIVIST, "parse")
