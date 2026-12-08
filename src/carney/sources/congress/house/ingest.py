"""House PTRs (CG-1 to CG-4, CG-8): the yearly index, then each report's PDF.

- ``discover_year`` reads a year's index zip and queues its PTRs (``congress_index_entry``).
- The shared pipeline (``congress/pipeline.py``) fetches each queued PDF, archives it, reads it
  (``read_report``) and loads it. Electronic reports are parsed (``house/pdf.py``); scanned
  paper reports are loaded without rows as unparsed (CG-4).
- ``daily`` reads this year's index (and last year's in January), then fetches what's new.
- ``backfill`` does every year from ``start_date``; ``bootstrap`` the current year (first start).
- ``reparse`` reads archived PDFs again; ``retry_failures`` fetches or parses failures again.
"""

from __future__ import annotations

import logging
from datetime import date

from sqlalchemy.orm import Session

from carney.db.models import CongressIndexEntry
from carney.db.models.congress import FAILED, HOUSE, PARSED, UNPARSED
from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.net.congress import Fetched
from carney.sources.congress import members, pipeline
from carney.sources.congress.context import CongressContext
from carney.sources.congress.house.index import (
    ELECTRONIC,
    IndexEntry,
    IndexFormatError,
    index_url,
    parse_index,
)
from carney.sources.congress.house.pdf import (
    MAX_BYTES,
    PARSER_VERSION,
    PtrParseError,
    ScannedDocumentError,
    parse_house_ptr,
)
from carney.sources.congress.model import Report
from carney.sources.congress.pipeline import (
    MAX_CONSECUTIVE_FETCH_FAILURES,
    MAX_FETCH_ATTEMPTS,
    SiteUnavailableError,
    map_assets,
)

logger = logging.getLogger(__name__)

#: ``ingest_run.source``, ``parse_error.source`` and ``source_state.source``.
SOURCE = "congress-house"
#: ``filing.source`` and the archive folder.
FILING_SOURCE = HOUSE
DATASET = "house-fd"
SCANNED = "scanned paper report"
HouseUnavailableError = SiteUnavailableError


def is_bootstrapped(session: Session) -> bool:
    return get_state(session, SOURCE, "coverage") is not None


# --- discovery ----------------------------------------------------------------------------------


def discover_year(ctx: CongressContext, run: Run, year: int) -> int:
    """Queue the PTRs of one year's index; returns how many were new."""
    url = index_url(year)
    fetched = ctx.house.get(url, max_bytes=50 * 1024 * 1024)
    if fetched is None:
        logger.info("no House index for %d yet", year)
        return 0
    entries = parse_index(fetched.content, year)
    with ctx.sessions() as session:
        ctx.archive.put(
            session,
            source=FILING_SOURCE,
            url=url,
            content=fetched.content,
            content_type=fetched.content_type,
        )
        new = queue_entries(session, entries)
        put_state(
            session,
            SOURCE,
            f"index:{year}",
            {"ptrs": len(entries), "checked_on": ctx.today().isoformat()},
        )
        session.commit()
    run.add(indexed=len(entries), queued=new)
    return new


def queue_entries(session: Session, entries: list[IndexEntry]) -> int:
    return pipeline.queue_entries(
        session,
        CHAMBER,
        (
            {
                "doc_id": e.doc_id,
                "kind": e.kind,
                "filer_last": e.last_name,
                "filer_first": e.first_name,
                "filer_name": e.name,
                "state_dst": e.state_dst,
                "filing_date": e.filing_date,
                "url": e.url,
                "extra": {"year": e.year},
            }
            for e in entries
        ),
    )


# --- reading ------------------------------------------------------------------------------------


def read_report(entry: CongressIndexEntry, content: bytes) -> tuple[Report, PtrParseError | None]:
    """What a PDF says, as a report to load; with the parse error when it couldn't be read."""
    report = Report(
        source=FILING_SOURCE,
        doc_id=entry.doc_id,
        dataset=DATASET,
        filed_date=entry.filing_date,
        url=entry.url,
        kind=entry.kind,
        chamber=HOUSE,
        filer_last=entry.filer_last,
        filer_first=entry.filer_first,
        filer_name=entry.filer_name,
        state_dst=entry.state_dst,
        parse_status=PARSED,
    )
    try:
        ptr = parse_house_ptr(content)
    except ScannedDocumentError as exc:
        report.parse_status, report.unparsed_reason, report.pages = UNPARSED, SCANNED, exc.pages
        return report, None
    except PtrParseError as exc:
        if entry.kind != ELECTRONIC:
            # A paper report with some text in it (a stamp, a cover sheet) is still a scan.
            report.parse_status, report.unparsed_reason = UNPARSED, SCANNED
            return report, None
        report.parse_status, report.unparsed_reason = FAILED, f"could not be read: {exc}"
        return report, exc
    report.pages, report.signed_on, report.rows = ptr.pages, ptr.signed_on, ptr.rows
    if ptr.doc_id and ptr.doc_id != entry.doc_id:
        exc = PtrParseError(f"the PDF says it is report {ptr.doc_id}")
        report.parse_status, report.unparsed_reason, report.rows = FAILED, str(exc), []
        return report, exc
    return report, None


def _fetch(ctx: CongressContext, url: str, max_bytes: int) -> Fetched | None:
    return ctx.house.get(url, max_bytes=max_bytes)


CHAMBER = pipeline.Chamber(
    source=SOURCE,
    filing_source=FILING_SOURCE,
    label="the House Clerk's site",
    parser_version=PARSER_VERSION,
    max_bytes=MAX_BYTES,
    read=read_report,
    fetch=_fetch,
)


# --- pipelines ----------------------------------------------------------------------------------


def _years(start: date, end: date) -> list[int]:
    return list(range(start.year, end.year + 1))


def process_pending(
    ctx: CongressContext,
    run: Run,
    *,
    years: list[int] | None = None,
    doc_ids: list[str] | None = None,
    limit: int | None = None,
) -> None:
    """Fetch, read and load queued reports (of ``years``), newest first."""
    pipeline.process_pending(
        ctx,
        CHAMBER,
        run,
        start=date(min(years), 1, 1) if years else None,
        end=date(max(years), 12, 31) if years else None,
        doc_ids=doc_ids,
        limit=limit,
    )


def daily(ctx: CongressContext, run: Run) -> None:
    """This year's index (and last year's in January), then every queued report."""
    members.refresh_if_stale(ctx, run)
    today = ctx.today()
    years = [today.year - 1, today.year] if today.month == 1 else [today.year]
    for year in years:
        discover_year(ctx, run, year)
    process_pending(ctx, run)
    map_assets(ctx, run)


def backfill(
    ctx: CongressContext,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    force: bool = False,
) -> None:
    """Every year's index from ``start`` (default ``start_date``), then the queued reports.
    ``force`` fetches reports already loaded again."""
    members.refresh_if_stale(ctx, run)
    start = start or ctx.settings.general.start_date
    end = end or ctx.today()
    years = _years(start, end)
    for year in years:
        run.note(year=year)
        discover_year(ctx, run, year)
        run.heartbeat()
    if force:
        pipeline.requeue(ctx, CHAMBER, start=start, end=end)
    process_pending(ctx, run, years=years)
    map_assets(ctx, run)
    pipeline.covered_from(ctx, CHAMBER, date(start.year, 1, 1))


def bootstrap(ctx: CongressContext, run: Run, *, years: int | None = None) -> None:
    """First start: members, then the reports of this year (and ``bootstrap_years`` before)."""
    members.refresh(ctx, run)
    back = ctx.settings.congress.bootstrap_years if years is None else years
    today = ctx.today()
    first = date(today.year - back, 1, 1)
    for year in _years(first, today):
        discover_year(ctx, run, year)
    process_pending(ctx, run, years=_years(first, today))
    map_assets(ctx, run)
    pipeline.covered_from(ctx, CHAMBER, first)


def reparse(
    ctx: CongressContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Read archived reports again: given ones, failed ones, or those read by an older parser."""
    pipeline.reparse(ctx, CHAMBER, run, accessions=accessions, failed=failed, outdated=outdated)


def retry_failures(ctx: CongressContext, run: Run, *, error_ids: list[int] | None = None) -> None:
    """Retry unresolved failures now: fetch failures are fetched again, the rest re-read."""
    pipeline.retry_failures(ctx, CHAMBER, run, error_ids=error_ids)


#: The CLI's "latest" and "catch-up" both mean the daily pass for Congress sources.
hourly = nightly = daily

__all__ = [
    "MAX_CONSECUTIVE_FETCH_FAILURES",
    "MAX_FETCH_ATTEMPTS",
    "SOURCE",
    "IndexFormatError",
    "backfill",
    "bootstrap",
    "daily",
    "discover_year",
    "is_bootstrapped",
    "process_pending",
    "reparse",
    "retry_failures",
]
