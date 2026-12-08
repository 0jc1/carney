"""What both chambers' report sources share (CG-1 to CG-4, ING-5).

A chamber's source lists its reports somewhere (the House's yearly index, the Senate's search)
and queues them in ``congress_index_entry``. From there it is the same for both:

- ``process_pending`` fetches each queued report, archives it (ING-5), reads it with the
  chamber's reader and loads it. A report not posted yet is fetched again on later runs and
  given up after ``MAX_FETCH_ATTEMPTS``; one that can't be read is loaded as failed, with its
  error recorded, so it is still listed with its link.
- A 403 stops the run: the site refuses automated access, and carney doesn't work around it
  (NF-C2). The chamber's source decides what that means.
- ``reparse`` reads archived reports again; ``retry_failures`` fetches or reads failures again;
  ``map_assets`` maps reported assets to securities after loading (S-31).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date

import httpx
from sqlalchemy import or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import CongressDocument, CongressIndexEntry, Filing, ParseError, RawDocument
from carney.db.models.congress import FAILED
from carney.ingest.bookkeeping import get_state, put_state, record_failure, resolve_failure
from carney.ingest.runs import Run
from carney.net.congress import CongressHttpError, Fetched, ResponseTooLargeError
from carney.sources.congress import securities
from carney.sources.congress.context import CongressContext
from carney.sources.congress.loader import load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report

logger = logging.getLogger(__name__)

PENDING, DONE = "pending", "done"
#: A report that can't be fetched this many times is left failed (retried by hand).
MAX_FETCH_ATTEMPTS = 5
#: Consecutive fetch failures that stop a run: the site is probably down.
MAX_CONSECUTIVE_FETCH_FAILURES = 5


class SiteUnavailableError(RuntimeError):
    """The chamber's site can't be used now: it refuses access, or keeps failing."""

    def __init__(self, message: str, *, refused: bool = False) -> None:
        super().__init__(message)
        self.refused = refused


@dataclass(frozen=True)
class Chamber:
    """One chamber's report source."""

    #: ``ingest_run.source``, ``parse_error.source`` and ``source_state.source``.
    source: str
    #: ``filing.source``, ``congress_index_entry.source`` and the archive folder.
    filing_source: str
    label: str
    parser_version: str
    max_bytes: int
    #: What a fetched document says, as a report to load; with the error when unreadable.
    read: Callable[[CongressIndexEntry, bytes], tuple[Report, Exception | None]]
    #: Fetch a report (None when not posted); may raise ``SiteUnavailableError``.
    fetch: Callable[[CongressContext, str, int], Fetched | None]


def queue_entries(session: Session, chamber: Chamber, entries: Iterable[dict]) -> int:
    """Queue listed reports (or update where and by whom they were filed); returns how many
    are new."""
    values = [{"source": chamber.filing_source, **e} for e in entries]
    if not values:
        return 0
    stmt = insert(CongressIndexEntry).values(values)
    # The listing is the authority on where a report is and who filed it; xmax = 0 marks the
    # rows inserted rather than updated.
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


def _load(
    ctx: CongressContext,
    chamber: Chamber,
    session: Session,
    run: Run,
    entry: CongressIndexEntry,
    content: bytes,
    raw_id: int,
    index: MemberIndex,
) -> None:
    """Read and load one fetched report, recording what happened."""
    report, error = chamber.read(entry, content)
    with session.begin_nested():
        loaded = load_report(
            session,
            report,
            index=index,
            parser_version=chamber.parser_version,
            late_days=ctx.settings.congress.late_days,
            raw_document_id=raw_id,
            discovered_at=entry.discovered_at,
        )
    if error is not None:
        record_failure(
            session,
            source=chamber.source,
            document_key=entry.doc_id,
            stage="parse",
            error=error,
            url=entry.url,
            raw_document_id=raw_id,
            parser_version=chamber.parser_version,
        )
        run.add(failed=1)
    else:
        resolve_failure(session, source=chamber.source, document_key=entry.doc_id)
        run.add(**{report.parse_status: 1})
    run.add(transactions=loaded.rows)


def _pending_ids(
    session: Session,
    chamber: Chamber,
    *,
    start: date | None,
    end: date | None,
    doc_ids: list[str] | None,
    limit: int | None,
) -> list[str]:
    stmt = (
        select(CongressIndexEntry.doc_id)
        .where(
            CongressIndexEntry.source == chamber.filing_source,
            CongressIndexEntry.status == PENDING,
        )
        .order_by(CongressIndexEntry.filing_date.desc(), CongressIndexEntry.doc_id.desc())
    )
    if start is not None:
        stmt = stmt.where(CongressIndexEntry.filing_date >= start)
    if end is not None:
        stmt = stmt.where(CongressIndexEntry.filing_date <= end)
    if doc_ids is not None:
        stmt = stmt.where(CongressIndexEntry.doc_id.in_(doc_ids))
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt))


def process_pending(
    ctx: CongressContext,
    chamber: Chamber,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    doc_ids: list[str] | None = None,
    limit: int | None = None,
) -> None:
    """Fetch, read and load queued reports, newest first."""
    with ctx.sessions() as session:
        todo = _pending_ids(session, chamber, start=start, end=end, doc_ids=doc_ids, limit=limit)
        index = MemberIndex.load(session)
    run.note(to_fetch=len(todo))
    failures_in_a_row = 0
    for doc_id in todo:
        run.heartbeat()
        with ctx.sessions() as session:
            entry = session.scalar(
                select(CongressIndexEntry)
                .where(
                    CongressIndexEntry.source == chamber.filing_source,
                    CongressIndexEntry.doc_id == doc_id,
                    CongressIndexEntry.status == PENDING,
                )
                .with_for_update(skip_locked=True)
            )
            if entry is None:
                continue
            entry.attempts += 1
            entry.attempted_at = ctx.now()
            fetch_error: Exception | None = None
            fetched = None
            try:
                fetched = chamber.fetch(ctx, entry.url, chamber.max_bytes)
                if fetched is None:
                    raise CongressHttpError(entry.url, 404, "not posted (yet)")
            except CongressHttpError as exc:
                if exc.refused:
                    # Not the report's fault: nothing is recorded against it.
                    raise SiteUnavailableError(
                        f"{chamber.label} refused access ({exc})", refused=True
                    ) from exc
                fetch_error = exc
            except (httpx.TransportError, ResponseTooLargeError) as exc:
                fetch_error = exc
            if fetch_error is not None or fetched is None:
                record_failure(
                    session,
                    source=chamber.source,
                    document_key=doc_id,
                    stage="fetch",
                    error=fetch_error,
                    url=entry.url,
                )
                if entry.attempts >= MAX_FETCH_ATTEMPTS:
                    entry.status = FAILED
                session.commit()
                run.add(fetch_failed=1)
                failures_in_a_row += 1
                if failures_in_a_row >= MAX_CONSECUTIVE_FETCH_FAILURES:
                    raise SiteUnavailableError(
                        f"{failures_in_a_row} reports in a row could not be fetched from "
                        f"{chamber.label}; last: {fetch_error}"
                    ) from fetch_error
                continue
            failures_in_a_row = 0
            raw = ctx.archive.put(
                session,
                source=chamber.filing_source,
                url=fetched.url,
                content=fetched.content,
                content_type=fetched.content_type,
            )
            try:
                _load(ctx, chamber, session, run, entry, fetched.content, raw.id, index)
            except Exception as exc:
                record_failure(
                    session,
                    source=chamber.source,
                    document_key=doc_id,
                    stage="load",
                    error=exc,
                    url=entry.url,
                    raw_document_id=raw.id,
                    parser_version=chamber.parser_version,
                )
                entry.status = FAILED
                session.commit()
                run.add(load_failed=1)
                logger.exception("%s report %s failed to load", chamber.label, doc_id)
                continue
            entry.status = DONE
            session.commit()
            run.add(fetched=1)


def requeue(
    ctx: CongressContext, chamber: Chamber, *, start: date | None = None, end: date | None = None
) -> None:
    """Queue reports already loaded again (a forced backfill)."""
    with ctx.sessions() as session:
        stmt = update(CongressIndexEntry).where(CongressIndexEntry.source == chamber.filing_source)
        if start is not None:
            stmt = stmt.where(CongressIndexEntry.filing_date >= start)
        if end is not None:
            stmt = stmt.where(CongressIndexEntry.filing_date <= end)
        session.execute(stmt.values(status=PENDING, attempts=0))
        session.commit()


def map_assets(ctx: CongressContext, run: Run) -> None:
    """Map the reported assets to securities (S-31), after loading."""
    run.note(stage="assets")
    with ctx.sessions() as session:
        run.add(**securities.map_with_archive(session, ctx.archive, ctx.today()))
        session.commit()


def covered_from(ctx: CongressContext, chamber: Chamber, first: date) -> None:
    """Record the earliest filing date loaded since (for the status page and backtests)."""
    with ctx.sessions() as session:
        state = get_state(session, chamber.source, "coverage")
        known = date.fromisoformat(state["from"]) if state else None
        if known is None or first < known:
            put_state(session, chamber.source, "coverage", {"from": first.isoformat()})
            session.commit()


def reparse(
    ctx: CongressContext,
    chamber: Chamber,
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
            .where(Filing.source == chamber.filing_source, Filing.raw_document_id.is_not(None))
        )
        conditions = []
        if accessions:
            conditions.append(Filing.accession.in_(accessions))
        if failed:
            conditions.append(CongressDocument.parse_status == FAILED)
        if outdated:
            conditions.append(Filing.parser_version != chamber.parser_version)
        if not conditions:
            return
        doc_ids = list(session.scalars(stmt.where(or_(*conditions)).order_by(Filing.accession)))
        index = MemberIndex.load(session)
    run.note(to_reparse=len(doc_ids))
    for doc_id in doc_ids:
        run.heartbeat()
        with ctx.sessions() as session:
            entry = session.get(CongressIndexEntry, (chamber.filing_source, doc_id))
            raw = session.scalar(
                select(RawDocument)
                .join(Filing, Filing.raw_document_id == RawDocument.id)
                .where(Filing.source == chamber.filing_source, Filing.accession == doc_id)
            )
            if entry is None or raw is None:
                continue
            content = ctx.archive.read(raw)
            try:
                _load(ctx, chamber, session, run, entry, content, raw.id, index)
            except Exception as exc:
                record_failure(
                    session,
                    source=chamber.source,
                    document_key=doc_id,
                    stage="load",
                    error=exc,
                    url=entry.url,
                    raw_document_id=raw.id,
                    parser_version=chamber.parser_version,
                )
                session.commit()
                run.add(load_failed=1)
                continue
            entry.status = DONE
            session.commit()
            run.add(reparsed=1)
    if doc_ids:
        map_assets(ctx, run)


def retry_failures(
    ctx: CongressContext,
    chamber: Chamber,
    run: Run,
    *,
    error_ids: list[int] | None = None,
) -> None:
    """Retry unresolved failures now: fetch failures are fetched again, the rest read again."""
    with ctx.sessions() as session:
        stmt = select(ParseError.document_key, ParseError.stage).where(
            ParseError.source == chamber.source, ParseError.resolved_at.is_(None)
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
                    CongressIndexEntry.source == chamber.filing_source,
                    CongressIndexEntry.doc_id.in_(refetch),
                )
                .values(status=PENDING, attempts=0)
            )
            session.commit()
    if refetch:
        process_pending(ctx, chamber, run, doc_ids=refetch)
        map_assets(ctx, run)
    if reread:
        reparse(ctx, chamber, run, accessions=reread, failed=False)
