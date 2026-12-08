"""Schedule 13D and 13G ingestion pipelines (ING-1, ING-2, 13D-1 to 13D-3).

There is no bulk data set for these schedules, so every pipeline works per filing:

- ``backfill``: the daily indexes from the start date (or a given range), then every filing
  found. Years of history are hundreds of thousands of filings, about half a day of fetching at
  the SEC's rate, so it runs only when asked.
- ``bootstrap``: the last ``schedule13.bootstrap_days`` days, on first start.
- ``hourly``: new filings from the latest-filings feed.
- ``nightly``: the daily indexes since the last pass, plus retries of failed fetches.
- ``reparse`` and ``retry_failures``: as for Forms 3/4/5 (ING-7).

Cursors (``source_state``, source ``sec-13dg``): ``coverage`` (first day covered).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from lxml import etree
from sqlalchemy.orm import Session

from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.sources.sec.context import SecContext
from carney.sources.sec.queue import (
    FormHandler,
    discover_current,
    discover_days,
    process_pending,
    requeue_failed,
)
from carney.sources.sec.queue import reparse as queue_reparse
from carney.sources.sec.queue import retry_failures as queue_retry_failures
from carney.sources.sec.schedule13.loader import load_stake
from carney.sources.sec.schedule13.model import FORMS_13DG, PARSER_VERSION
from carney.sources.sec.schedule13.parser import (
    Schedule13ParseError,
    parse_schedule13_submission,
)
from carney.xmlsafe import UnsafeXmlError

SOURCE = "sec-13dg"
#: Feed form types to poll: the feed matches by prefix, so these cover the amendments too.
FEED_TYPES = ("SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G")
FEED_MAX_PAGES = 10
HOURLY_LOOKBACK_DAYS = 3
NIGHTLY_DEFAULT_DAYS = 7

PARSE_ERRORS: tuple[type[BaseException], ...] = (
    Schedule13ParseError,
    UnsafeXmlError,
    etree.XMLSyntaxError,
    ValueError,
)


def load_submission(
    session: Session, content: bytes, raw_document_id: int, *, replace: bool = False
) -> int:
    """Parse a full submission and load it; returns the number of reporting persons stored."""
    filing = parse_schedule13_submission(content)
    return load_stake(session, filing, raw_document_id=raw_document_id, replace=replace)


def reload_submission(session: Session, content: bytes, raw_document_id: int) -> int:
    return load_submission(session, content, raw_document_id, replace=True)


HANDLER = FormHandler(
    source=SOURCE,
    forms=FORMS_13DG,
    load=load_submission,
    parse_errors=PARSE_ERRORS,
    parser_version=PARSER_VERSION,
    reload=reload_submission,
)


def _coverage(session: Session) -> date | None:
    value = (get_state(session, SOURCE, "coverage") or {}).get("from")
    return date.fromisoformat(value) if value else None


def _extend_coverage(ctx: SecContext, start: date) -> None:
    with ctx.sessions() as session:
        current = _coverage(session)
        if current is None or start < current:
            put_state(session, SOURCE, "coverage", {"from": start.isoformat()})
        session.commit()


def is_bootstrapped(session: Session) -> bool:
    return _coverage(session) is not None


def backfill(
    ctx: SecContext,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    force: bool = False,
) -> None:
    """Load 13D and 13G filings filed in [start, end] (default: the configured start date to
    today) from the daily indexes. Safe to interrupt and rerun. ``force`` is accepted for
    symmetry with the other sources: filings already loaded are kept either way (use reparse)."""
    del force
    today = ctx.today()
    start = start or ctx.settings.general.start_date
    end = min(end or today, today)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    _extend_coverage(ctx, start)
    run.note(stage=f"daily indexes from {start}")
    discover_days(ctx, run, handler=HANDLER, start=start, end=end)
    run.note(stage="fetching filings")
    process_pending(ctx, run, handlers=[HANDLER], since=start)


def bootstrap(ctx: SecContext, run: Run, *, days: int | None = None) -> None:
    """First run: the filings of the last few months."""
    days = days or ctx.settings.schedule13.bootstrap_days
    start = max(ctx.settings.general.start_date, ctx.today() - timedelta(days=days))
    run.note(since=start.isoformat())
    backfill(ctx, run, start=start)


def hourly(ctx: SecContext, run: Run) -> None:
    """New filings from the latest-filings feed (NF-P4)."""
    discover_current(ctx, run, handler=HANDLER, feed_types=FEED_TYPES, max_pages=FEED_MAX_PAGES)
    since = ctx.today() - timedelta(days=HOURLY_LOOKBACK_DAYS)
    process_pending(ctx, run, handlers=[HANDLER], newest_first=True, since=since)


def nightly(ctx: SecContext, run: Run) -> None:
    """Catch up from the daily indexes (anything the feed missed) and retry failed fetches."""
    today = ctx.today()
    with ctx.sessions() as session:
        requeued = requeue_failed(session, handler=HANDLER)
        coverage = _coverage(session)
        session.commit()
    run.add(requeued=requeued)
    start = max(
        today - timedelta(days=NIGHTLY_DEFAULT_DAYS) if coverage is None else coverage,
        ctx.settings.general.start_date,
    )
    discover_days(ctx, run, handler=HANDLER, start=start, end=today)
    process_pending(ctx, run, handlers=[HANDLER])


def reparse(
    ctx: SecContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Parse archived 13D and 13G filings again, without downloading (ING-5, ING-7)."""
    queue_reparse(
        ctx, run, handler=HANDLER, accessions=accessions, failed=failed, outdated=outdated
    )


def retry_failures(ctx: SecContext, run: Run, *, error_ids: Sequence[int] | None = None) -> None:
    queue_retry_failures(ctx, run, handler=HANDLER, error_ids=error_ids)
