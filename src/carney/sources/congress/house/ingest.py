"""House PTRs (CG-1 to CG-4, CG-8): the yearly index, then each report's PDF.

- ``discover_year`` reads a year's index zip and queues its PTRs (``congress_index_entry``).
- ``process_pending`` fetches each queued PDF, archives it (ING-5), reads it and loads it.
  Electronic reports are parsed (``house/pdf.py``); scanned paper reports are loaded without rows
  as unparsed (CG-4). A PDF that can't be read is loaded as failed, with the error recorded for
  the status page, so it is still listed with its link.
- ``daily`` reads this year's index (and last year's in January), then fetches what's new.
- ``backfill`` does every year from ``start_date``; ``bootstrap`` the current year (first start).
- ``reparse`` reads archived PDFs again; ``retry_failures`` fetches or parses failures again.
"""

from __future__ import annotations

import logging
from datetime import date

import httpx
from sqlalchemy import or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import CongressDocument, CongressIndexEntry, Filing, ParseError, RawDocument
from carney.db.models.congress import FAILED, HOUSE, PARSED, UNPARSED
from carney.ingest.bookkeeping import get_state, put_state, record_failure, resolve_failure
from carney.ingest.runs import Run
from carney.net.congress import CongressHttpError, ResponseTooLargeError
from carney.sources.congress import members, securities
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
from carney.sources.congress.loader import load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report

logger = logging.getLogger(__name__)

#: ``ingest_run.source``, ``parse_error.source`` and ``source_state.source``.
SOURCE = "congress-house"
#: ``filing.source`` and the archive folder.
FILING_SOURCE = HOUSE
DATASET = "house-fd"
PENDING, DONE = "pending", "done"
#: A report whose PDF can't be fetched this many times is left failed (retried by hand).
MAX_FETCH_ATTEMPTS = 5
#: Consecutive fetch failures that stop a run: the site is probably down.
MAX_CONSECUTIVE_FETCH_FAILURES = 5
SCANNED = "scanned paper report"


class HouseUnavailableError(RuntimeError):
    pass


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
    if not entries:
        return 0
    stmt = insert(CongressIndexEntry).values(
        [
            {
                "source": FILING_SOURCE,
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
        ]
    )
    # The index is the authority on where a report is and who filed it; xmax = 0 marks the rows
    # inserted rather than updated.
    result = session.execute(
        stmt.on_conflict_do_update(
            index_elements=[CongressIndexEntry.source, CongressIndexEntry.doc_id],
            set_={
                c: stmt.excluded[c]
                for c in ("kind", "filer_last", "filer_first", "filer_name", "state_dst", "url")
            },
        ).returning(text("xmax = 0"))
    )
    return sum(1 for (inserted,) in result if inserted)


# --- fetching, reading and loading --------------------------------------------------------------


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


def _load(
    ctx: CongressContext,
    session: Session,
    run: Run,
    entry: CongressIndexEntry,
    content: bytes,
    raw_id: int,
    index: MemberIndex,
) -> None:
    """Read and load one fetched report, recording what happened."""
    report, error = read_report(entry, content)
    with session.begin_nested():
        loaded = load_report(
            session,
            report,
            index=index,
            parser_version=PARSER_VERSION,
            late_days=ctx.settings.congress.late_days,
            raw_document_id=raw_id,
            discovered_at=entry.discovered_at,
        )
    if error is not None:
        record_failure(
            session,
            source=SOURCE,
            document_key=entry.doc_id,
            stage="parse",
            error=error,
            url=entry.url,
            raw_document_id=raw_id,
            parser_version=PARSER_VERSION,
        )
        run.add(failed=1)
    else:
        resolve_failure(session, source=SOURCE, document_key=entry.doc_id)
        run.add(**{report.parse_status: 1})
    run.add(transactions=loaded.rows)


def _pending_ids(
    session: Session, *, years: list[int] | None, doc_ids: list[str] | None, limit: int | None
) -> list[str]:
    stmt = (
        select(CongressIndexEntry.doc_id)
        .where(CongressIndexEntry.source == FILING_SOURCE, CongressIndexEntry.status == PENDING)
        .order_by(CongressIndexEntry.filing_date.desc(), CongressIndexEntry.doc_id.desc())
    )
    if years:
        stmt = stmt.where(
            CongressIndexEntry.filing_date >= date(min(years), 1, 1),
            CongressIndexEntry.filing_date <= date(max(years), 12, 31),
        )
    if doc_ids is not None:
        stmt = stmt.where(CongressIndexEntry.doc_id.in_(doc_ids))
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt))


def process_pending(
    ctx: CongressContext,
    run: Run,
    *,
    years: list[int] | None = None,
    doc_ids: list[str] | None = None,
    limit: int | None = None,
) -> None:
    """Fetch, read and load queued reports, newest first."""
    with ctx.sessions() as session:
        todo = _pending_ids(session, years=years, doc_ids=doc_ids, limit=limit)
        index = MemberIndex.load(session)
    run.note(to_fetch=len(todo))
    failures_in_a_row = 0
    for doc_id in todo:
        run.heartbeat()
        with ctx.sessions() as session:
            entry = session.scalar(
                select(CongressIndexEntry)
                .where(
                    CongressIndexEntry.source == FILING_SOURCE,
                    CongressIndexEntry.doc_id == doc_id,
                    CongressIndexEntry.status == PENDING,
                )
                .with_for_update(skip_locked=True)
            )
            if entry is None:
                continue
            entry.attempts += 1
            entry.attempted_at = ctx.now()
            try:
                fetched = ctx.house.get(entry.url, max_bytes=MAX_BYTES)
                if fetched is None:
                    raise CongressHttpError(entry.url, 404, "not posted (yet)")
            except (CongressHttpError, httpx.TransportError, ResponseTooLargeError) as exc:
                record_failure(
                    session,
                    source=SOURCE,
                    document_key=doc_id,
                    stage="fetch",
                    error=exc,
                    url=entry.url,
                )
                if entry.attempts >= MAX_FETCH_ATTEMPTS:
                    entry.status = FAILED
                session.commit()
                run.add(fetch_failed=1)
                failures_in_a_row += 1
                if failures_in_a_row >= MAX_CONSECUTIVE_FETCH_FAILURES:
                    raise HouseUnavailableError(
                        f"{failures_in_a_row} reports in a row could not be fetched; last: {exc}"
                    ) from exc
                continue
            failures_in_a_row = 0
            raw = ctx.archive.put(
                session,
                source=FILING_SOURCE,
                url=fetched.url,
                content=fetched.content,
                content_type=fetched.content_type,
            )
            try:
                _load(ctx, session, run, entry, fetched.content, raw.id, index)
            except Exception as exc:
                record_failure(
                    session,
                    source=SOURCE,
                    document_key=doc_id,
                    stage="load",
                    error=exc,
                    url=entry.url,
                    raw_document_id=raw.id,
                    parser_version=PARSER_VERSION,
                )
                entry.status = FAILED
                session.commit()
                run.add(load_failed=1)
                logger.exception("House report %s failed to load", doc_id)
                continue
            entry.status = DONE
            session.commit()
            run.add(fetched=1)


# --- pipelines ----------------------------------------------------------------------------------


def _years(start: date, end: date) -> list[int]:
    return list(range(start.year, end.year + 1))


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
        with ctx.sessions() as session:
            session.execute(
                update(CongressIndexEntry)
                .where(
                    CongressIndexEntry.source == FILING_SOURCE,
                    CongressIndexEntry.filing_date.between(start, end),
                )
                .values(status=PENDING, attempts=0)
            )
            session.commit()
    process_pending(ctx, run, years=years)
    map_assets(ctx, run)
    _covered_from(ctx, date(start.year, 1, 1))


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
    _covered_from(ctx, first)


def map_assets(ctx: CongressContext, run: Run) -> None:
    """Map the reported assets to securities (S-31), after loading."""
    run.note(stage="assets")
    with ctx.sessions() as session:
        run.add(**securities.map_with_archive(session, ctx.archive, ctx.today()))
        session.commit()


def _covered_from(ctx: CongressContext, first: date) -> None:
    with ctx.sessions() as session:
        state = get_state(session, SOURCE, "coverage")
        known = date.fromisoformat(state["from"]) if state else None
        if known is None or first < known:
            put_state(session, SOURCE, "coverage", {"from": first.isoformat()})
            session.commit()


def reparse(
    ctx: CongressContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Read archived reports again: given ones, failed ones, or those read by an older parser."""
    with ctx.sessions() as session:
        stmt = (
            select(Filing.accession)
            .join(CongressDocument, CongressDocument.filing_id == Filing.id)
            .where(Filing.source == FILING_SOURCE, Filing.raw_document_id.is_not(None))
        )
        conditions = []
        if accessions:
            conditions.append(Filing.accession.in_(accessions))
        if failed:
            conditions.append(CongressDocument.parse_status == FAILED)
        if outdated:
            conditions.append(Filing.parser_version != PARSER_VERSION)
        if not conditions:
            return
        doc_ids = list(session.scalars(stmt.where(or_(*conditions)).order_by(Filing.accession)))
        index = MemberIndex.load(session)
    run.note(to_reparse=len(doc_ids))
    for doc_id in doc_ids:
        run.heartbeat()
        with ctx.sessions() as session:
            entry = session.get(CongressIndexEntry, (FILING_SOURCE, doc_id))
            raw = session.scalar(
                select(RawDocument)
                .join(Filing, Filing.raw_document_id == RawDocument.id)
                .where(Filing.source == FILING_SOURCE, Filing.accession == doc_id)
            )
            if entry is None or raw is None:
                continue
            content = ctx.archive.read(raw)
            try:
                _load(ctx, session, run, entry, content, raw.id, index)
            except Exception as exc:
                record_failure(
                    session,
                    source=SOURCE,
                    document_key=doc_id,
                    stage="load",
                    error=exc,
                    url=entry.url,
                    raw_document_id=raw.id,
                    parser_version=PARSER_VERSION,
                )
                session.commit()
                run.add(load_failed=1)
                continue
            entry.status = DONE
            session.commit()
            run.add(reparsed=1)
    if doc_ids:
        map_assets(ctx, run)


def retry_failures(ctx: CongressContext, run: Run, *, error_ids: list[int] | None = None) -> None:
    """Retry unresolved failures now: fetch failures are fetched again, the rest re-read."""
    with ctx.sessions() as session:
        stmt = select(ParseError.document_key, ParseError.stage).where(
            ParseError.source == SOURCE, ParseError.resolved_at.is_(None)
        )
        if error_ids:
            stmt = stmt.where(ParseError.id.in_(error_ids))
        failures = session.execute(stmt).all()
        refetch = [key for key, stage in failures if stage == "fetch"]
        reread = [key for key, stage in failures if stage != "fetch"]
        if refetch:
            session.execute(
                update(CongressIndexEntry)
                .where(
                    CongressIndexEntry.source == FILING_SOURCE,
                    CongressIndexEntry.doc_id.in_(refetch),
                )
                .values(status=PENDING, attempts=0)
            )
            session.commit()
    if refetch:
        process_pending(ctx, run, doc_ids=refetch)
        map_assets(ctx, run)
    if reread:
        reparse(ctx, run, accessions=reread, failed=False)


#: The CLI's "latest" and "catch-up" both mean the daily pass for Congress sources.
hourly = nightly = daily

__all__ = [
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
