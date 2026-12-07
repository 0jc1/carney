"""The EDGAR per-filing work queue, ``sec_index_entry`` (ING-1, ING-3, ING-5, ING-7, NF-R1).

Filings are *discovered* from the daily indexes and the latest-filings feed, keyed by accession
number so rediscovery never queues a filing twice. *Processing* takes pending entries one at a
time (``FOR UPDATE SKIP LOCKED``, so several jobs can work the queue at once), fetches the full
submission, archives it, and hands it to the handler for its form type. Failures are recorded
per document and never stop the queue, except repeated fetch failures, which mean the SEC is
unreachable or blocking us.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filing, ParseError, RawDocument, SecIndexEntry
from carney.ingest.bookkeeping import (
    get_states,
    put_state,
    record_failure,
    resolve_failure,
)
from carney.ingest.runs import Run
from carney.net.sec import ResponseTooLargeError, SecHttpError
from carney.sources.sec.context import SecContext
from carney.sources.sec.edgar import daily_index_url, parse_master_index, submission_url
from carney.sources.sec.feed import PAGE_SIZE, current_feed_url, parse_current_feed

logger = logging.getLogger(__name__)

#: ``source`` of archived SEC documents.
ARCHIVE_SOURCE = "sec"
#: Days of the daily index re-read on every pass, in case a late file was incomplete.
RECHECK_DAYS = 2
#: A missing daily index older than this is a holiday, not a late file.
MISSING_AFTER_DAYS = 7
#: Fetches that may fail in a row before the queue gives up on the SEC for this run.
MAX_CONSECUTIVE_FETCH_FAILURES = 5
#: Failed entries are retried automatically this many times.
MAX_ATTEMPTS = 5

PENDING, DONE, FAILED, SKIPPED = "pending", "done", "failed", "skipped"


class SecUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class FormHandler:
    """How to load one family of forms (e.g. Forms 3/4/5) from a full submission."""

    #: Name used for run records, cursors and failures, e.g. ``sec-insider``.
    source: str
    forms: frozenset[str]
    #: (session, submission bytes, raw_document id) -> rows loaded
    load: Callable[[Session, bytes, int], int]
    #: Exceptions meaning "this document can't be parsed" (retry after a parser upgrade).
    parse_errors: tuple[type[BaseException], ...]
    parser_version: str
    #: Like ``load``, but replaces rows already loaded from the same document (``reparse``).
    reload: Callable[[Session, bytes, int], int] | None = None


@dataclass(frozen=True)
class Discovered:
    accession: str
    form_type: str
    filed_date: date
    cik: str
    company_name: str | None


def discover(session: Session, entries: Iterable[Discovered], *, via: str) -> int:
    """Queue filings not seen before; returns how many were new."""
    unique: dict[str, Discovered] = {}
    for e in entries:
        unique.setdefault(e.accession, e)
    values = [
        {
            "accession": e.accession,
            "form_type": e.form_type,
            "filed_date": e.filed_date,
            "cik": e.cik,
            "company_name": e.company_name,
            "discovered_via": via,
        }
        for e in unique.values()
    ]
    new = 0
    for i in range(0, len(values), 2000):
        stmt = (
            insert(SecIndexEntry)
            .values(values[i : i + 2000])
            .on_conflict_do_nothing(index_elements=[SecIndexEntry.accession])
            .returning(SecIndexEntry.accession)
        )
        new += len(session.execute(stmt).all())
    return new


def weekdays(start: date, end: date) -> Iterable[date]:
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


def _read_daily_index(ctx: SecContext, session: Session, day: date) -> str | None:
    url = daily_index_url(day)
    archived = session.scalar(
        select(RawDocument)
        .where(RawDocument.url == url)
        .order_by(RawDocument.fetched_at.desc())
        .limit(1)
    )
    if archived is not None and (ctx.today() - day).days > RECHECK_DAYS:
        return ctx.archive.read(archived).decode("latin-1")
    fetched = ctx.client.get(url)
    if fetched is None:
        return None
    ctx.archive.put(
        session,
        source=ARCHIVE_SOURCE,
        url=url,
        content=fetched.content,
        content_type=fetched.content_type,
    )
    return fetched.content.decode("latin-1")


def discover_days(
    ctx: SecContext, run: Run, *, handler: FormHandler, start: date, end: date
) -> None:
    """Queue the handler's forms from the daily index of every business day in [start, end].

    Days already read are skipped (cursor per day in ``source_state``), except the most recent
    ones. Weekdays without an index are SEC holidays once they are old enough.
    """
    today = ctx.today()
    with ctx.sessions() as session:
        states = get_states(session, handler.source, "daily-index:")
    for day in weekdays(start, min(end, today)):
        key = f"daily-index:{day.isoformat()}"
        if key in states:
            continue
        run.note(day=day.isoformat())
        with ctx.sessions() as session:
            text = _read_daily_index(ctx, session, day)
            age = (today - day).days
            if text is None:
                run.add(index_days_missing=1)
                if age > MISSING_AFTER_DAYS:
                    put_state(session, handler.source, key, {"status": "missing"})
            else:
                entries = [
                    Discovered(e.accession, e.form_type, e.filed_date, e.cik, e.company_name)
                    for e in parse_master_index(text)
                    if e.form_type in handler.forms
                ]
                new = discover(session, entries, via="daily-index")
                run.add(index_days=1, discovered=new)
                if age > RECHECK_DAYS:
                    put_state(
                        session, handler.source, key, {"status": "done", "entries": len(entries)}
                    )
            session.commit()
        run.heartbeat()


def discover_current(
    ctx: SecContext, run: Run, *, handler: FormHandler, feed_types: Sequence[str], max_pages: int
) -> None:
    """Queue the handler's forms from the latest-filings feed, newest first.

    Paging stops at the first page that brings nothing new: everything older is already known.
    """
    for feed_type in feed_types:
        for page in range(max_pages):
            fetched = ctx.client.get(current_feed_url(feed_type, start=page * PAGE_SIZE))
            if fetched is None:
                break
            entries = parse_current_feed(fetched.content)
            run.add(feed_pages=1)
            if not entries:
                break
            # Prefer the issuer's CIK where the feed lists several companies for one filing.
            entries.sort(key=lambda e: e.role != "Issuer")
            wanted: list[Discovered] = []
            for e in entries:
                filed = e.filed_date or (e.accepted_at.date() if e.accepted_at else None)
                if e.form_type in handler.forms and filed is not None:
                    wanted.append(Discovered(e.accession, e.form_type, filed, e.cik, e.name))
            with ctx.sessions() as session:
                new = discover(session, wanted, via="current-feed")
                session.commit()
            run.add(discovered=new)
            run.heartbeat()
            if wanted and new == 0:
                break


def _already_loaded(session: Session, accession: str) -> bool:
    return (
        session.scalar(
            select(Filing.id).where(Filing.source == "sec", Filing.accession == accession)
        )
        is not None
    )


def _process_entry(
    ctx: SecContext, session: Session, entry: SecIndexEntry, handler: FormHandler
) -> tuple[str, int]:
    """Process one entry; returns (outcome, rows loaded)."""
    entry.attempts += 1
    entry.processed_at = func.now()
    if _already_loaded(session, entry.accession):
        entry.status = DONE
        return "already_loaded", 0
    url = submission_url(entry.cik, entry.accession)
    try:
        fetched = ctx.client.get(url)
    except (SecHttpError, ResponseTooLargeError, httpx.HTTPError) as exc:
        record_failure(
            session,
            source=handler.source,
            document_key=entry.accession,
            stage="fetch",
            error=exc,
            url=url,
        )
        entry.status = FAILED
        return "fetch_failed", 0
    if fetched is None:
        record_failure(
            session,
            source=handler.source,
            document_key=entry.accession,
            stage="fetch",
            error="not found (404)",
            url=url,
        )
        entry.status = FAILED
        return "not_found", 0
    raw = ctx.archive.put(
        session,
        source=ARCHIVE_SOURCE,
        url=url,
        content=fetched.content,
        content_type=fetched.content_type,
    )
    try:
        with session.begin_nested():
            rows = handler.load(session, fetched.content, raw.id)
    except handler.parse_errors as exc:
        stage = "parse"
        error: BaseException = exc
    except Exception as exc:
        stage = "load"
        error = exc
    else:
        resolve_failure(session, source=handler.source, document_key=entry.accession)
        entry.status = DONE
        return "loaded", rows
    logger.warning("%s %s failed: %s", entry.accession, stage, error)
    record_failure(
        session,
        source=handler.source,
        document_key=entry.accession,
        stage=stage,
        error=error,
        url=url,
        raw_document_id=raw.id,
        parser_version=handler.parser_version,
    )
    entry.status = FAILED
    return f"{stage}_failed", 0


def process_pending(
    ctx: SecContext,
    run: Run,
    *,
    handlers: Sequence[FormHandler],
    newest_first: bool = False,
    since: date | None = None,
    accessions: Collection[str] | None = None,
    limit: int | None = None,
) -> int:
    """Fetch, archive and load pending entries (only ``accessions``, if given); returns how many
    were processed."""
    by_form = {form: h for h in handlers for form in h.forms}
    order = (
        (SecIndexEntry.filed_date.desc(), SecIndexEntry.accession.desc())
        if newest_first
        else (SecIndexEntry.filed_date, SecIndexEntry.accession)
    )
    processed = 0
    failures_in_a_row = 0
    while limit is None or processed < limit:
        run.heartbeat()
        with ctx.sessions() as session:
            stmt = select(SecIndexEntry).where(
                SecIndexEntry.status == PENDING, SecIndexEntry.form_type.in_(list(by_form))
            )
            if since is not None:
                stmt = stmt.where(SecIndexEntry.filed_date >= since)
            if accessions is not None:
                stmt = stmt.where(SecIndexEntry.accession.in_(list(accessions)))
            entry = session.scalars(
                stmt.order_by(*order).limit(1).with_for_update(skip_locked=True)
            ).first()
            if entry is None:
                break
            outcome, rows = _process_entry(ctx, session, entry, by_form[entry.form_type])
            session.commit()
        processed += 1
        run.add(**{outcome: 1}, rows=rows)
        if outcome == "fetch_failed":
            failures_in_a_row += 1
            if failures_in_a_row >= MAX_CONSECUTIVE_FETCH_FAILURES:
                raise SecUnavailableError(
                    f"{failures_in_a_row} fetches failed in a row; stopping until the next run"
                )
        else:
            failures_in_a_row = 0
    return processed


def requeue_failed(
    session: Session, *, handler: FormHandler, max_attempts: int = MAX_ATTEMPTS
) -> int:
    """Put entries that failed to fetch or load back in the queue (parse failures wait for a
    parser upgrade and ``reparse``)."""
    failed = select(ParseError.document_key).where(
        ParseError.source == handler.source,
        ParseError.resolved_at.is_(None),
        ParseError.stage.in_(["fetch", "load"]),
    )
    return session.execute(
        update(SecIndexEntry)
        .where(
            SecIndexEntry.status == FAILED,
            SecIndexEntry.attempts < max_attempts,
            SecIndexEntry.accession.in_(failed),
        )
        .values(status=PENDING)
    ).rowcount


def requeue(session: Session, accessions: Collection[str]) -> int:
    """Put entries back in the queue now, with their automatic retries restored (a manual
    retry from the status page or the CLI)."""
    if not accessions:
        return 0
    return session.execute(
        update(SecIndexEntry)
        .where(
            SecIndexEntry.accession.in_(list(accessions)),
            SecIndexEntry.status.in_([FAILED, PENDING]),
        )
        .values(status=PENDING, attempts=0)
    ).rowcount


# --- parsing again (ING-5, ING-7) ----------------------------------------------------------------


@dataclass(frozen=True)
class _Reparse:
    accession: str
    raw_document_id: int


def _reparse_candidates(
    session: Session,
    handler: FormHandler,
    *,
    accessions: Collection[str] | None,
    failed: bool,
    outdated: bool,
) -> list[_Reparse]:
    """Archived documents of the handler's forms to parse again. Only the handler's own failures
    and filings count: other sources share the ``filing`` table."""
    found: dict[str, int] = {}
    failures = select(ParseError.document_key, ParseError.raw_document_id).where(
        ParseError.source == handler.source,
        ParseError.resolved_at.is_(None),
        ParseError.stage.in_(["parse", "load"]),
        ParseError.raw_document_id.is_not(None),
    )
    filings = select(Filing.accession, Filing.raw_document_id).where(
        Filing.source == "sec",
        Filing.dataset == "edgar",
        Filing.form_type.in_(sorted(handler.forms)),
        Filing.raw_document_id.is_not(None),
    )
    if failed:
        found.update(session.execute(failures).all())
    if outdated:
        found.update(
            session.execute(filings.where(Filing.parser_version != handler.parser_version)).all()
        )
    if accessions:
        wanted = list(accessions)
        found.update(session.execute(filings.where(Filing.accession.in_(wanted))).all())
        found.update(session.execute(failures.where(ParseError.document_key.in_(wanted))).all())
    return [_Reparse(acc, doc) for acc, doc in sorted(found.items())]


def reparse(
    ctx: SecContext,
    run: Run,
    *,
    handler: FormHandler,
    accessions: Collection[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Parse archived submissions again, without downloading (ING-5, ING-7).

    ``failed``: documents whose parse or load failed. ``outdated``: filings parsed by an older
    parser version. ``accessions``: specific filings.
    """
    reload = handler.reload or handler.load
    with ctx.sessions() as session:
        candidates = _reparse_candidates(
            session, handler, accessions=accessions, failed=failed, outdated=outdated
        )
    run.note(candidates=len(candidates))
    for item in candidates:
        run.heartbeat()
        with ctx.sessions() as session:
            doc = session.get(RawDocument, item.raw_document_id)
            if doc is None:
                run.add(missing_documents=1)
                continue
            try:
                content = ctx.archive.read(doc)
            except FileNotFoundError:
                run.add(missing_documents=1)
                continue
            try:
                with session.begin_nested():
                    rows = reload(session, content, doc.id)
            except handler.parse_errors as exc:
                stage, error = "parse", exc
            except Exception as exc:  # recorded per document; the run goes on (ING-7)
                stage, error = "load", exc
            else:
                resolve_failure(session, source=handler.source, document_key=item.accession)
                entry = session.get(SecIndexEntry, item.accession)
                if entry is not None:
                    entry.status = DONE
                run.add(reparsed=1, rows=rows)
                session.commit()
                continue
            logger.warning("%s %s failed again: %s", item.accession, stage, error)
            record_failure(
                session,
                source=handler.source,
                document_key=item.accession,
                stage=stage,
                error=error,
                url=doc.url,
                raw_document_id=doc.id,
                parser_version=handler.parser_version,
            )
            run.add(**{f"{stage}_failed": 1})
            session.commit()


def retry_failures(
    ctx: SecContext, run: Run, *, handler: FormHandler, error_ids: Sequence[int] | None = None
) -> None:
    """Retry the handler's unresolved failures now (ING-7), all of them or the given
    ``parse_error`` ids (ids of other sources are ignored).

    Failed fetches are fetched again. Failed parses and loads are parsed again from the archived
    copy, without downloading.
    """
    with ctx.sessions() as session:
        stmt = select(ParseError.document_key, ParseError.stage, ParseError.raw_document_id).where(
            ParseError.source == handler.source, ParseError.resolved_at.is_(None)
        )
        if error_ids is not None:
            stmt = stmt.where(ParseError.id.in_(list(error_ids)))
        failures = session.execute(stmt).all()
        refetch = sorted({key for key, stage, doc in failures if stage == "fetch" or doc is None})
        from_archive = sorted({key for key, _, doc in failures if doc is not None} - set(refetch))
        requeued = requeue(session, refetch)
        session.commit()
    run.add(requeued=requeued)
    if refetch:
        process_pending(ctx, run, handlers=[handler], accessions=refetch)
    if from_archive:
        reparse(ctx, run, handler=handler, accessions=from_archive, failed=False)
