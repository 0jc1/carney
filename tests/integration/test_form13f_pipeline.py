"""The 13F pipelines against a fake SEC: data sets, daily indexes, the feed, resumption."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select

from carney.config import Settings
from carney.db.models import Filing, Filing13F, Holding13F, ParseError, SecIndexEntry
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.net.sec import SecClient
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.edgar import daily_index_url, submission_url
from carney.sources.sec.feed import current_feed_url
from carney.sources.sec.form13f import ingest as form13f
from carney.sources.sec.form13f.bulk import DATASETS_PAGE
from carney.sources.sec.form13f.ingest import bootstrap_start
from tests.integration.test_sec_pipeline import FakeSec, NoLimit, feed, index
from tests.support import (
    FORM13F_2022,
    FORM13F_2026,
    VALID_UA,
    FakeFigi,
    dataset_without,
    form13f_submission,
)

pytestmark = pytest.mark.db

BASE = "https://www.sec.gov/files/structureddata/data/form-13f-data-sets/"
ZIP_2022 = BASE + "2022q4_form13f.zip"
ZIP_2026 = (
    "https://www.sec.gov/files/datastandardsinnovation/data/form-13f-data-sets/"
    "01jun2026-31aug2026_form13f.zip"
)
LISTING = "".join(
    f'<a href="{url.removeprefix("https://www.sec.gov")}">x</a>' for url in (ZIP_2022, ZIP_2026)
).encode()
KITE = "0000919574-26-005428"  # CIK 1687444, filed 2026-08-14
CRCM = ("0001483234-26-000003", "0001483234-26-000005", "0001483234-26-000006")
CAPITAL_NT = "0000017283-26-000007"  # CIK 17283
TODAY = date(2026, 9, 4)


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
        context.figi = FakeFigi().client()
        yield context


def run_for(ctx: SecContext, kind: str = "test"):
    return start_run(ctx.engine, source=form13f.SOURCE, kind=kind, triggered_by="test")


def accessions(ctx: SecContext) -> dict[str, str]:
    """Loaded 13F filings: accession -> dataset."""
    with ctx.sessions() as session:
        return dict(
            session.execute(
                select(Filing.accession, Filing.dataset).join(
                    Filing13F, Filing13F.filing_id == Filing.id
                )
            ).all()
        )


def holdings(ctx: SecContext) -> int:
    with ctx.sessions() as session:
        return session.scalar(select(func.count()).select_from(Holding13F)) or 0


def current_report(ctx: SecContext, accessions: tuple[str, ...]) -> set[str]:
    with ctx.sessions() as session:
        return set(
            session.scalars(
                select(Filing.accession).where(
                    Filing.accession.in_(accessions), Filing.superseded_by_id.is_(None)
                )
            )
        )


def serve_data_sets(fake: FakeSec, *, held_back: set[str] = frozenset()) -> None:
    fake.routes[DATASETS_PAGE] = LISTING
    fake.routes[ZIP_2022] = FORM13F_2022.read_bytes()
    fake.routes[ZIP_2026] = dataset_without(set(held_back), FORM13F_2026)


def test_backfill_loads_data_sets_then_filings_after_them(ctx: SecContext, fake: FakeSec) -> None:
    # Two filings are missing from the data set (they will come from the daily index), and the
    # index also lists a Form 4, which is not this pipeline's.
    serve_data_sets(fake, held_back={KITE, CRCM[2]})
    fake.routes[daily_index_url(date(2026, 9, 1))] = index(
        f"1687444|Kite Lake Capital Management (UK) LLP|13F-HR|20260901|edgar/data/1687444/{KITE}.txt",
        "108312|Woodward, Inc.|4|20260901|edgar/data/108312/0000950170-24-127503.txt",
    )
    fake.routes[daily_index_url(date(2026, 9, 2))] = index(
        f"1483234|CRCM LP|13F-HR/A|20260902|edgar/data/1483234/{CRCM[2]}.txt"
    )
    fake.routes[submission_url("1687444", KITE)] = form13f_submission(KITE)
    fake.routes[submission_url("1483234", CRCM[2])] = form13f_submission(CRCM[2])

    with run_for(ctx, "backfill") as run:
        form13f.backfill(ctx, run, start=date(2022, 10, 1))
    loaded = accessions(ctx)
    assert len(loaded) == 23
    assert (loaded[KITE], loaded[CRCM[2]], loaded[CRCM[0]]) == ("edgar", "edgar", "sec-form13f")
    assert holdings(ctx) == 392
    assert run.stats["datasets_loaded"] == 2
    assert run.stats["loaded"] == 2
    # The amendment fetched later joins the data set's filings of the same report.
    assert current_report(ctx, CRCM) == {CRCM[2]}
    with ctx.sessions() as session:
        assert get_state(session, form13f.SOURCE, "datasets") == {"through": "2026-08-31"}
        assert get_state(session, form13f.SOURCE, "coverage") == {"from": "2022-10-01"}
        assert get_state(session, form13f.SOURCE, "dataset:2022q4")["status"] == "done"
        assert form13f.is_bootstrapped(session)
        queued = set(session.scalars(select(SecIndexEntry.form_type)))
    assert queued == {"13F-HR", "13F-HR/A"}

    # Running again downloads only the listing page and the recent daily indexes.
    before = len(fake.requests)
    with run_for(ctx, "backfill") as again:
        form13f.backfill(ctx, again, start=date(2022, 10, 1))
    assert DATASETS_PAGE in fake.requests[before:]
    assert not {ZIP_2022, ZIP_2026} & set(fake.requests[before:])
    assert again.stats["datasets_skipped"] == 2
    assert (len(accessions(ctx)), holdings(ctx)) == (23, 392)


def test_interrupted_load_resumes_without_duplicates(
    ctx: SecContext, fake: FakeSec, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_data_sets(fake)
    monkeypatch.setattr(form13f, "BATCH_FILINGS", 4)
    real_load = form13f.load_filings
    calls = 0

    def failing_load(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("worker stopped")
        return real_load(*args, **kwargs)

    monkeypatch.setattr(form13f, "load_filings", failing_load)
    with pytest.raises(RuntimeError), run_for(ctx, "backfill") as run:
        form13f.backfill(ctx, run, start=date(2026, 6, 1), end=date(2026, 8, 31))
    assert len(accessions(ctx)) == 4
    with ctx.sessions() as session:
        state = get_state(session, form13f.SOURCE, "dataset:01jun2026-31aug2026")
    assert state["status"] == "downloaded"  # not done: the window is loaded again

    monkeypatch.setattr(form13f, "load_filings", real_load)
    with run_for(ctx, "backfill") as run:
        form13f.backfill(ctx, run, start=date(2026, 6, 1), end=date(2026, 8, 31))
    assert (run.stats["inserted"], run.stats["skipped"]) == (8, 4)
    assert (len(accessions(ctx)), holdings(ctx)) == (12, 122)
    assert fake.requests.count(ZIP_2026) == 1  # the archived copy was reused
    assert current_report(ctx, CRCM) == {CRCM[2]}


def test_partial_window_is_completed_later(ctx: SecContext, fake: FakeSec) -> None:
    serve_data_sets(fake)
    with run_for(ctx, "backfill") as run:
        form13f.backfill(ctx, run, start=date(2026, 6, 1), end=date(2026, 8, 14))
    early = len(accessions(ctx))
    assert 0 < early < 12
    with ctx.sessions() as session:
        filed = set(
            session.scalars(
                select(Filing.filed_date).join(Filing13F, Filing13F.filing_id == Filing.id)
            )
        )
    assert max(filed) <= date(2026, 8, 14)
    with run_for(ctx, "backfill") as run:
        form13f.backfill(ctx, run, start=date(2026, 6, 1), end=date(2026, 8, 31))
    assert (run.stats["skipped"], run.stats["inserted"]) == (early, 12 - early)
    assert len(accessions(ctx)) == 12


def test_bootstrap_loads_the_last_months(ctx: SecContext, fake: FakeSec) -> None:
    serve_data_sets(fake)
    with run_for(ctx, "bootstrap") as run:
        form13f.bootstrap(ctx, run, months=3)
    assert run.stats["datasets_loaded"] == 1  # not 2022
    assert len(accessions(ctx)) == 12
    with ctx.sessions() as session:
        assert get_state(session, form13f.SOURCE, "coverage") == {"from": "2026-06-04"}


def test_bootstrap_start() -> None:
    assert bootstrap_start(date(2026, 12, 7), 6) == date(2026, 6, 7)
    assert bootstrap_start(date(2026, 8, 31), 6) == date(2026, 2, 28)
    assert bootstrap_start(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert bootstrap_start(date(2026, 1, 15), 13) == date(2024, 12, 15)


def test_hourly_reads_the_feed(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("13F-HR", start=0)] = feed(
        (KITE, "13F-HR", "1687444", "2026-09-03")
    )
    fake.routes[current_feed_url("13F-NT", start=0)] = feed(
        (CAPITAL_NT, "13F-NT", "17283", "2026-09-03")
    )
    fake.routes[submission_url("1687444", KITE)] = form13f_submission(KITE)
    fake.routes[submission_url("17283", CAPITAL_NT)] = form13f_submission(CAPITAL_NT)
    with run_for(ctx, "hourly") as run:
        form13f.hourly(ctx, run)
    assert accessions(ctx) == {KITE: "edgar", CAPITAL_NT: "edgar"}
    assert holdings(ctx) == 16


def test_parse_failures_are_recorded_under_13f(ctx: SecContext, fake: FakeSec) -> None:
    broken = form13f_submission(KITE).replace(b"</informationTable>", b"")
    fake.routes[current_feed_url("13F-HR", start=0)] = feed(
        (KITE, "13F-HR", "1687444", "2026-09-03")
    )
    fake.routes[submission_url("1687444", KITE)] = broken
    with run_for(ctx, "hourly") as run:
        form13f.hourly(ctx, run)
    assert run.stats["parse_failed"] == 1
    with ctx.sessions() as session:
        error = session.scalars(select(ParseError)).one()
    assert (error.source, error.document_key, error.stage) == (form13f.SOURCE, KITE, "parse")
    assert accessions(ctx) == {}
