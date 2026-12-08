"""The Form 3/4/5 pipelines against a fake SEC: data sets, daily indexes, the feed, the queue."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, func, select

from carney.config import Settings
from carney.db.models import Filing, IngestRun, InsiderTxn, ParseError, SecIndexEntry
from carney.ingest.bookkeeping import get_state, record_failure
from carney.ingest.runs import start_run
from carney.net.sec import SecClient
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.edgar import daily_index_url, submission_url
from carney.sources.sec.feed import current_feed_url
from carney.sources.sec.ownership import ingest as insider
from carney.sources.sec.ownership.bulk import DATASETS_PAGE
from carney.sources.sec.ownership.xml_parser import OwnershipParseError
from carney.sources.sec.queue import (
    Discovered,
    FormHandler,
    SecUnavailableError,
    discover,
    process_pending,
    requeue_failed,
)
from tests.support import VALID_UA, dataset_without, submission

pytestmark = pytest.mark.db

WOODWARD = "0000950170-24-127503"  # issuer CIK 108312
MONACHIL = "0001953807-24-000001"  # issuer CIK 1867714
ZIP_URL = (
    "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/"
    "2024q4_form345.zip"
)
LISTING = f'<a href="{ZIP_URL.removeprefix("https://www.sec.gov")}">2024 Q4</a>'.encode()
INDEX_HEADER = (
    "Description:           Daily Index of EDGAR Dissemination Feed\n"
    "CIK|Company Name|Form Type|Date Filed|File Name\n" + "-" * 80 + "\n"
)


def index(*lines: str) -> bytes:
    return (INDEX_HEADER + "\n".join(lines) + "\n").encode()


def feed(*entries: tuple[str, str, str, str]) -> bytes:
    """A latest-filings page: (accession, form, cik, filed date) per entry."""
    body = "".join(
        f"<entry><title>{form} - SOMEONE ({cik}) (Issuer)</title>"
        f'<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; {filed} &lt;b&gt;AccNo:&lt;/b&gt;</summary>'
        f"<updated>{filed}T18:00:00-05:00</updated>"
        f'<category scheme="https://www.sec.gov/" label="form type" term="{form}"/>'
        f"<id>urn:tag:sec.gov,2008:accession-number={acc}</id></entry>"
        for acc, form, cik, filed in entries
    )
    return f'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">{body}</feed>'.encode()


class FakeSec:
    """Serves fixed responses by URL; anything else is a 404."""

    def __init__(self) -> None:
        self.routes: dict[str, bytes | int] = {}
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        body = self.routes.get(url)
        if body is None:
            return httpx.Response(404)
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, content=body)


class NoLimit:
    def acquire(self) -> None:
        pass

    def penalize(self, seconds: float) -> None:
        pass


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
        yield context


def run_for(ctx: SecContext, kind: str = "test"):
    return start_run(ctx.engine, source=insider.SOURCE, kind=kind, triggered_by="test")


def filings(ctx: SecContext) -> dict[str, Filing]:
    with ctx.sessions() as session:
        return {f.accession: f for f in session.scalars(select(Filing))}


def entries(ctx: SecContext) -> dict[str, SecIndexEntry]:
    with ctx.sessions() as session:
        return {e.accession: e for e in session.scalars(select(SecIndexEntry))}


def serve_submissions(fake: FakeSec) -> None:
    fake.routes[submission_url("0000108312", WOODWARD)] = submission(WOODWARD)
    fake.routes[submission_url("0001867714", MONACHIL)] = submission(MONACHIL)


def test_backfill_loads_data_sets_then_filings_after_them(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[DATASETS_PAGE] = LISTING
    fake.routes[ZIP_URL] = dataset_without({WOODWARD, MONACHIL})
    fake.routes[daily_index_url(date(2025, 1, 2))] = index(
        f"108312|Woodward, Inc.|4|20250102|edgar/data/108312/{WOODWARD}.txt",
        f"1454930|Cromwell Thomas G|4|20250102|edgar/data/1454930/{WOODWARD}.txt",
        f"1867714|Monachil Credit Income Fund|4|20250102|edgar/data/1867714/{MONACHIL}.txt",
        "1000275|ROYAL BANK OF CANADA|424B2|20250102|edgar/data/1000275/0000950103-25-000001.txt",
    )
    serve_submissions(fake)
    ctx.today_override = date(2025, 1, 20)

    with run_for(ctx, "backfill") as run:
        insider.backfill(ctx, run, start=date(2024, 10, 1), end=date(2025, 1, 3))

    loaded = filings(ctx)
    assert len(loaded) == 13
    assert loaded[WOODWARD].dataset == "edgar"
    assert loaded[WOODWARD].accepted_at is not None
    assert loaded[MONACHIL].dataset == "edgar"
    assert {f.dataset for a, f in loaded.items() if a not in {WOODWARD, MONACHIL}} == {
        "sec-form345"
    }
    # Bulk rows point at the archived zip; per-filing rows at their own document.
    assert loaded["0001104659-24-119724"].raw_document_id != loaded[WOODWARD].raw_document_id
    assert {e.status for e in entries(ctx).values()} == {"done"}
    assert set(entries(ctx)) == {WOODWARD, MONACHIL}  # the 424B2 isn't queued
    assert run.stats["datasets_loaded"] == 1
    assert run.stats["inserted"] == 11
    assert run.stats["loaded"] == 2
    with ctx.sessions() as session:
        assert get_state(session, insider.SOURCE, "dataset:2024q4")["status"] == "done"
        assert get_state(session, insider.SOURCE, "datasets") == {"through": "2024-12-31"}
        assert get_state(session, insider.SOURCE, "coverage") == {"from": "2024-10-01"}
        assert get_state(session, insider.SOURCE, "daily-index:2025-01-02")["status"] == "done"
        # No index for New Year's Day (old enough to be a holiday, not a late file).
        assert get_state(session, insider.SOURCE, "daily-index:2025-01-01") == {"status": "missing"}
        assert insider.is_bootstrapped(session)
    assert any(p.suffix == ".bin" for p in ctx.archive.root.rglob("*"))

    # Running again downloads nothing but the listing page and changes nothing.
    before = len(fake.requests)
    with run_for(ctx, "backfill") as again:
        insider.backfill(ctx, again, start=date(2024, 10, 1), end=date(2025, 1, 3))
    assert fake.requests[before:] == [DATASETS_PAGE]
    counters = {k: v for k, v in again.stats.items() if isinstance(v, int)}
    assert counters == {"datasets_skipped": 1}
    assert len(filings(ctx)) == 13


def test_backfill_reuses_the_archived_zip_after_an_interruption(
    ctx: SecContext, fake: FakeSec
) -> None:
    fake.routes[DATASETS_PAGE] = LISTING
    fake.routes[ZIP_URL] = dataset_without(set())
    ctx.today_override = date(2025, 1, 20)
    with run_for(ctx) as run:
        insider._dataset_file(ctx, run, insider.list_datasets(LISTING.decode())[0], force=False)
    # Interrupted after the download: the rerun loads from the archive.
    with run_for(ctx) as run:
        insider.backfill(ctx, run, start=date(2024, 10, 1), end=date(2024, 12, 31))
    assert fake.requests.count(ZIP_URL) == 1
    assert len(filings(ctx)) == 13


def test_hourly_reads_the_feed_until_nothing_is_new(ctx: SecContext, fake: FakeSec) -> None:
    page = feed(
        (WOODWARD, "4", "0000108312", "2024-11-15"),
        (MONACHIL, "4", "0001867714", "2024-11-15"),
        ("0000000001-24-000001", "424B2", "0000000001", "2024-11-15"),
    )
    fake.routes[current_feed_url("4", start=0)] = page
    fake.routes[current_feed_url("4", start=100)] = page  # nothing new: stop paging
    serve_submissions(fake)
    ctx.today_override = date(2024, 11, 15)

    with run_for(ctx, "hourly") as run:
        insider.hourly(ctx, run)

    assert set(filings(ctx)) == {WOODWARD, MONACHIL}
    feed_requests = [u for u in fake.requests if "getcurrent" in u]
    assert feed_requests == [
        current_feed_url("4", start=0),
        current_feed_url("4", start=100),
        current_feed_url("3", start=0),
        current_feed_url("5", start=0),
    ]
    assert run.stats["discovered"] == 2
    assert run.stats["loaded"] == 2


def test_failures_are_recorded_and_retried(ctx: SecContext, fake: FakeSec) -> None:
    fake.routes[current_feed_url("4", start=0)] = feed(
        (WOODWARD, "4", "0000108312", "2024-11-15"),
        (MONACHIL, "4", "0001867714", "2024-11-15"),
    )
    fake.routes[submission_url("0000108312", WOODWARD)] = b"<SEC-DOCUMENT>not a filing"
    ctx.today_override = date(2024, 11, 15)

    with run_for(ctx) as run:
        insider.hourly(ctx, run)

    queued = entries(ctx)
    assert queued[WOODWARD].status == queued[MONACHIL].status == "failed"
    with ctx.sessions() as session:
        errors = {e.document_key: e for e in session.scalars(select(ParseError))}
    assert errors[WOODWARD].stage == "parse"
    assert errors[WOODWARD].raw_document_id is not None  # archived even though it failed
    assert errors[MONACHIL].stage == "fetch"
    assert run.stats["parse_failed"] == run.stats["not_found"] == 1

    # The nightly pass retries the fetch failure, not the parse failure.
    serve_submissions(fake)
    with run_for(ctx, "nightly") as run:
        insider.nightly(ctx, run)
    queued = entries(ctx)
    assert queued[MONACHIL].status == "done"
    assert queued[WOODWARD].status == "failed"
    with ctx.sessions() as session:
        assert session.get(ParseError, errors[MONACHIL].id).resolved_at is not None


def test_reparse_fixes_failed_documents_from_the_archive(ctx: SecContext, fake: FakeSec) -> None:
    def broken(session, content, raw_document_id):  # a parser bug, since fixed
        raise OwnershipParseError("unsupported layout")

    buggy = FormHandler(
        source=insider.SOURCE,
        forms=insider.HANDLER.forms,
        load=broken,
        parse_errors=insider.PARSE_ERRORS,
        parser_version="old",
    )
    fake.routes[current_feed_url("4", start=0)] = feed((WOODWARD, "4", "0000108312", "2024-11-15"))
    serve_submissions(fake)
    ctx.today_override = date(2024, 11, 15)
    with run_for(ctx) as run:
        insider.discover_current(ctx, run, handler=insider.HANDLER, feed_types=("4",), max_pages=1)
        process_pending(ctx, run, handlers=[buggy])
    assert entries(ctx)[WOODWARD].status == "failed"
    fetched_before = len(fake.requests)

    with run_for(ctx, "reparse") as run:
        insider.reparse(ctx, run)

    assert len(fake.requests) == fetched_before  # nothing downloaded again
    assert run.stats["reparsed"] == 1
    assert entries(ctx)[WOODWARD].status == "done"
    assert filings(ctx)[WOODWARD].dataset == "edgar"
    with ctx.sessions() as session:
        assert session.scalar(select(ParseError.resolved_at)) is not None
        rows = session.scalar(select(func.count()).select_from(InsiderTxn))
    assert rows == 5
    # Reparsing a loaded filing replaces its rows rather than duplicating them.
    with run_for(ctx, "reparse") as run:
        insider.reparse(ctx, run, accessions=[WOODWARD], failed=False)
    with ctx.sessions() as session:
        assert session.scalar(select(func.count()).select_from(InsiderTxn)) == 5


def test_retry_fetches_again_or_reparses_from_the_archive(ctx: SecContext, fake: FakeSec) -> None:
    def broken(session, content, raw_document_id):  # a parser bug, since fixed
        raise OwnershipParseError("unsupported layout")

    buggy = FormHandler(
        source=insider.SOURCE,
        forms=insider.HANDLER.forms,
        load=broken,
        parse_errors=insider.PARSE_ERRORS,
        parser_version="old",
    )
    fake.routes[current_feed_url("4", start=0)] = feed(
        (WOODWARD, "4", "0000108312", "2024-11-15"), (MONACHIL, "4", "0001867714", "2024-11-15")
    )
    woodward_url = submission_url("0000108312", WOODWARD)
    fake.routes[woodward_url] = submission(WOODWARD)  # Monachil's is not there yet: a 404
    ctx.today_override = date(2024, 11, 15)
    with run_for(ctx) as run:
        insider.discover_current(ctx, run, handler=insider.HANDLER, feed_types=("4",), max_pages=1)
        process_pending(ctx, run, handlers=[buggy])
    with ctx.sessions() as session:
        failures = {e.document_key: e for e in session.scalars(select(ParseError))}
    assert {k: e.stage for k, e in failures.items()} == {WOODWARD: "parse", MONACHIL: "fetch"}

    # Retry one failure: it is fetched again, and only it.
    fake.routes[submission_url("0001867714", MONACHIL)] = submission(MONACHIL)
    with run_for(ctx, "retry") as run:
        insider.retry_failures(ctx, run, error_ids=[failures[MONACHIL].id])
    assert (entries(ctx)[MONACHIL].status, entries(ctx)[WOODWARD].status) == ("done", "failed")
    assert run.stats["requeued"] == 1

    # Retry the rest: the parse failure is parsed again from the archive, not downloaded.
    fetched = fake.requests.count(woodward_url)
    with run_for(ctx, "retry") as run:
        insider.retry_failures(ctx, run)
    assert fake.requests.count(woodward_url) == fetched
    assert run.stats["reparsed"] == 1
    assert {e.status for e in entries(ctx).values()} == {"done"}
    with ctx.sessions() as session:
        unresolved = select(func.count()).select_from(ParseError)
        assert session.scalar(unresolved.where(ParseError.resolved_at.is_(None))) == 0


def test_queue_stops_when_the_sec_keeps_failing(ctx: SecContext, fake: FakeSec) -> None:
    with ctx.sessions() as session:
        discover(
            session,
            [
                Discovered(f"0000000001-24-{i:06d}", "4", date(2024, 11, 15), "0000000001", "X")
                for i in range(8)
            ],
            via="test",
        )
        session.commit()
    for i in range(8):
        fake.routes[submission_url("0000000001", f"0000000001-24-{i:06d}")] = 503
    with pytest.raises(SecUnavailableError), run_for(ctx) as run:
        process_pending(ctx, run, handlers=[insider.HANDLER])
    statuses = [e.status for e in entries(ctx).values()]
    assert statuses.count("failed") == 5
    assert statuses.count("pending") == 3
    with ctx.sessions() as session:
        assert session.scalar(select(IngestRun.status)) == "failed"
        assert requeue_failed(session, handler=insider.HANDLER) == 5


def test_reparse_and_retry_leave_other_sources_alone(ctx: SecContext, fake: FakeSec) -> None:
    """Other SEC sources share ``filing`` and ``parse_error``: the insider pipeline must not
    parse their documents with the Form 4 parser."""
    fake.routes[current_feed_url("4", start=0)] = feed((WOODWARD, "4", "0000108312", "2024-11-15"))
    serve_submissions(fake)
    ctx.today_override = date(2024, 11, 15)
    with run_for(ctx) as run:
        insider.discover_current(ctx, run, handler=insider.HANDLER, feed_types=("4",), max_pages=1)
        process_pending(ctx, run, handlers=[insider.HANDLER])
    other = "0000000002-24-000001"
    with ctx.sessions() as session:
        raw_id = filings(ctx)[WOODWARD].raw_document_id
        session.add(
            Filing(
                source="sec",
                accession=other,
                form_type="13F-HR",
                filed_date=date(2024, 11, 14),
                public_date=date(2024, 11, 14),
                dataset="edgar",
                raw_document_id=raw_id,
                parser_version="someone-else-1",
            )
        )
        record_failure(
            session,
            source="sec-13f",
            document_key="0000000002-24-000002",
            stage="parse",
            error="not ours",
            raw_document_id=raw_id,
        )
        session.commit()
        other_failure = session.scalar(select(ParseError.id))

    with run_for(ctx, "reparse") as run:
        insider.reparse(ctx, run, accessions=[other], outdated=True)
    assert run.stats["candidates"] == 0
    with run_for(ctx, "retry") as run:
        insider.retry_failures(ctx, run, error_ids=[other_failure])
    assert run.stats == {"requeued": 0}
    with ctx.sessions() as session:
        assert session.scalar(select(ParseError.resolved_at)) is None
