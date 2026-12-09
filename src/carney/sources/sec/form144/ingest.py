"""Form 144 ingestion pipelines (ING-1, ING-2, 144-1).

Form 144 has been filed electronically, as XML, only since April 2023 (paper notices before then
are not on EDGAR in a readable form), so coverage starts at the later of ``general.start_date``
and that date. There is no bulk data set: every pipeline works per filing, like Schedules 13D
and 13G.

- ``backfill``: the daily indexes from the start, then every notice found (about 30,000 a year,
  hours of fetching), only when asked.
- ``bootstrap``: the last ``form144.bootstrap_days`` days, on first start.
- ``hourly``: new notices from the latest-filings feed.
- ``nightly``: the daily indexes since the last pass, plus retries of failed fetches.
- ``reparse`` and ``retry_failures``: as for Forms 3/4/5 (ING-7).

Cursors (``source_state``, source ``sec-144``): ``coverage`` (first day covered).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from lxml import etree
from sqlalchemy.orm import Session

from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.sources.sec.context import SecContext
from carney.sources.sec.form144.loader import load_notice
from carney.sources.sec.form144.model import ELECTRONIC_FROM, FORMS_144, PARSER_VERSION
from carney.sources.sec.form144.parser import Form144ParseError, parse_form144_submission
from carney.sources.sec.queue import (
    FormHandler,
    discover_current,
    discover_days,
    process_pending,
    requeue_failed,
)
from carney.sources.sec.queue import reparse as queue_reparse
from carney.sources.sec.queue import retry_failures as queue_retry_failures
from carney.xmlsafe import UnsafeXmlError

SOURCE = "sec-144"
#: The feed matches form types by prefix: "144" covers "144/A".
FEED_TYPES = ("144",)
FEED_MAX_PAGES = 10
HOURLY_LOOKBACK_DAYS = 3
NIGHTLY_DEFAULT_DAYS = 7

PARSE_ERRORS: tuple[type[BaseException], ...] = (
    Form144ParseError,
    UnsafeXmlError,
    etree.XMLSyntaxError,
    ValueError,
)


def load_submission(
    session: Session, content: bytes, raw_document_id: int, *, replace: bool = False
) -> int:
    notice = parse_form144_submission(content)
    return load_notice(session, notice, raw_document_id=raw_document_id, replace=replace)


def reload_submission(session: Session, content: bytes, raw_document_id: int) -> int:
    return load_submission(session, content, raw_document_id, replace=True)


HANDLER = FormHandler(
    source=SOURCE,
    forms=FORMS_144,
    load=load_submission,
    parse_errors=PARSE_ERRORS,
    parser_version=PARSER_VERSION,
    reload=reload_submission,
)


def _coverage(session: Session) -> date | None:
    value = (get_state(session, SOURCE, "coverage") or {}).get("from")
    return date.fromisoformat(value) if value else None


def is_bootstrapped(session: Session) -> bool:
    return _coverage(session) is not None


def earliest(ctx: SecContext) -> date:
    return max(ctx.settings.general.start_date, ELECTRONIC_FROM)


def backfill(
    ctx: SecContext,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    force: bool = False,
) -> None:
    """Load notices filed in [start, end] (default: the earliest covered day to today) from the
    daily indexes. Safe to interrupt and rerun; ``force`` is accepted for symmetry (use reparse
    to load stored notices again)."""
    del force
    today = ctx.today()
    start = max(start or earliest(ctx), ELECTRONIC_FROM)
    end = min(end or today, today)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    with ctx.sessions() as session:
        current = _coverage(session)
        if current is None or start < current:
            put_state(session, SOURCE, "coverage", {"from": start.isoformat()})
        session.commit()
    run.note(stage=f"daily indexes from {start}")
    discover_days(ctx, run, handler=HANDLER, start=start, end=end)
    run.note(stage="fetching notices")
    process_pending(ctx, run, handlers=[HANDLER], since=start)


def bootstrap(ctx: SecContext, run: Run, *, days: int | None = None) -> None:
    """First run: the notices of the last few months."""
    days = days or ctx.settings.form144.bootstrap_days
    start = max(earliest(ctx), ctx.today() - timedelta(days=days))
    run.note(since=start.isoformat())
    backfill(ctx, run, start=start)


def hourly(ctx: SecContext, run: Run) -> None:
    """New notices from the latest-filings feed (NF-P4)."""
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
        earliest(ctx),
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
    queue_reparse(
        ctx, run, handler=HANDLER, accessions=accessions, failed=failed, outdated=outdated
    )


def retry_failures(ctx: SecContext, run: Run, *, error_ids: Sequence[int] | None = None) -> None:
    queue_retry_failures(ctx, run, handler=HANDLER, error_ids=error_ids)
