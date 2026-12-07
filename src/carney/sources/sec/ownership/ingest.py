"""Forms 3, 4 and 5 ingestion pipelines (ING-1, ING-2, ING-9, NF-U1).

- ``backfill``: the quarterly data sets for every quarter they cover from the start date, then
  per-filing ingestion (daily indexes) for the period after the latest data set (ING-9).
- ``bootstrap``: the last 30 days, per filing, so a fresh install shows recent data (NF-U1).
- ``hourly``: new filings from the latest-filings feed (NF-P4).
- ``nightly``: the daily indexes since the last pass, plus retries of failed fetches.
- ``reparse``: archived documents parsed again, after a fix or a parser upgrade (ING-7).
- ``retry_failures``: failed documents now: fetched again, or parsed again from the archive.

Cursors (``source_state``, source ``sec-insider``): ``dataset:<YYYYqN>`` per data set,
``datasets`` (last day covered by loaded data sets), ``daily-index:<date>`` per day read, and
``coverage`` (first day the per-filing pipeline is responsible for).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from lxml import etree
from sqlalchemy import select
from sqlalchemy.orm import Session

from carney.db.models import Filing, ParseError, RawDocument, SecIndexEntry
from carney.ingest.bookkeeping import get_state, put_state, record_failure, resolve_failure
from carney.ingest.runs import Run
from carney.sources.sec.context import SecContext
from carney.sources.sec.ownership.bulk import (
    DATASETS_PAGE,
    DatasetError,
    DatasetRef,
    list_datasets,
    read_dataset,
)
from carney.sources.sec.ownership.loader import LoadResult, load_filings
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS, PARSER_VERSION, OwnershipFiling
from carney.sources.sec.ownership.xml_parser import (
    OwnershipParseError,
    parse_ownership_submission,
)
from carney.sources.sec.queue import (
    ARCHIVE_SOURCE,
    DONE,
    FormHandler,
    discover_current,
    discover_days,
    process_pending,
    requeue,
    requeue_failed,
)
from carney.xmlsafe import UnsafeXmlError

logger = logging.getLogger(__name__)

SOURCE = "sec-insider"
#: Feed form types to poll; amendments are listed under their base form.
FEED_TYPES = ("4", "3", "5")
#: Feed pages read per form type and pass (100 entries each, two entries per filing or more).
FEED_MAX_PAGES = 20
BOOTSTRAP_DAYS = 30
#: The hourly pass works only on recent filings; older backlog is the backfill's job.
HOURLY_LOOKBACK_DAYS = 3
#: Nightly pass when nothing says where per-filing coverage starts.
NIGHTLY_DEFAULT_DAYS = 7
BATCH_SIZE = 2000

PARSE_ERRORS: tuple[type[BaseException], ...] = (
    OwnershipParseError,
    UnsafeXmlError,
    etree.XMLSyntaxError,
    ValueError,
)


def load_submission(session: Session, content: bytes, raw_document_id: int) -> int:
    """Parse a full submission and load it; returns the number of rows stored."""
    filing = parse_ownership_submission(content)
    result = load_filings(session, [filing], raw_document_ids={filing.accession: raw_document_id})
    return result.rows


HANDLER = FormHandler(
    source=SOURCE,
    forms=OWNERSHIP_FORMS,
    load=load_submission,
    parse_errors=PARSE_ERRORS,
    parser_version=PARSER_VERSION,
)


# --- quarterly data sets ---------------------------------------------------------------------


def _state_date(state: dict | None, key: str) -> date | None:
    value = (state or {}).get(key)
    return date.fromisoformat(value) if value else None


def _dataset_file(ctx: SecContext, run: Run, ref: DatasetRef, force: bool) -> tuple[Path, int]:
    """The data set zip in the archive, downloaded unless an archived copy is recorded."""
    key = f"dataset:{ref.label}"
    with ctx.sessions() as session:
        state = get_state(session, SOURCE, key) or {}
        doc_id = state.get("raw_document_id")
        doc = session.get(RawDocument, doc_id) if doc_id and not force else None
        if doc is not None and ctx.archive.path_of(doc).exists():
            return ctx.archive.path_of(doc), doc.id
    ctx.tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = ctx.tmp_dir / f"{ref.label}_form345.zip"
    run.note(stage=f"downloading {ref.label}")
    downloaded = ctx.client.download(ref.url, tmp)
    if downloaded is None:
        raise DatasetError(f"{ref.url} not found")
    sha256, size = downloaded
    with ctx.sessions() as session:
        doc = ctx.archive.put_file(
            session,
            source=ARCHIVE_SOURCE,
            url=ref.url,
            path=tmp,
            sha256=sha256,
            content_type="application/zip",
        )
        put_state(session, SOURCE, key, {"status": "downloaded", "raw_document_id": doc.id})
        session.commit()
        run.add(datasets_downloaded=1, bytes_downloaded=size)
        return ctx.archive.path_of(doc), doc.id


def _batches(filings: Iterator[OwnershipFiling], size: int) -> Iterator[list[OwnershipFiling]]:
    batch: list[OwnershipFiling] = []
    for f in filings:
        batch.append(f)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _load_dataset(
    ctx: SecContext,
    run: Run,
    path: Path,
    raw_document_id: int,
    *,
    start: date,
    end: date,
    replace: bool,
) -> LoadResult:
    total = LoadResult()
    in_range = (f for f in read_dataset(path) if f.filed_date and start <= f.filed_date <= end)
    for batch in _batches(in_range, BATCH_SIZE):
        with ctx.sessions() as session:
            result = load_filings(
                session,
                batch,
                raw_document_ids=dict.fromkeys((f.accession for f in batch), raw_document_id),
                replace=replace,
            )
            session.commit()
        total.inserted += result.inserted
        total.replaced += result.replaced
        total.skipped += result.skipped
        total.rows += result.rows
        run.add(
            inserted=result.inserted,
            replaced=result.replaced,
            skipped=result.skipped,
            rows=result.rows,
        )
        run.heartbeat()
    return total


def backfill_datasets(
    ctx: SecContext, run: Run, *, start: date, end: date, force: bool = False
) -> date | None:
    """Load every data set overlapping [start, end]; returns the last day the published data
    sets cover (None if there are none), so the caller knows where per-filing work begins."""
    page = ctx.client.get(DATASETS_PAGE)
    if page is None:
        raise DatasetError(f"{DATASETS_PAGE} not found")
    refs = list_datasets(page.content.decode("utf-8", errors="replace"))
    if not refs:
        raise DatasetError("the data set page lists no Form 3/4/5 data sets (layout changed?)")
    published_through = max(r.end for r in refs)
    for ref in refs:
        if ref.end < start or ref.start > end:
            continue
        lo, hi = max(start, ref.start), min(end, ref.end)
        key = f"dataset:{ref.label}"
        with ctx.sessions() as session:
            state = get_state(session, SOURCE, key)
        done_from, done_to = _state_date(state, "from"), _state_date(state, "to")
        if (
            not force
            and (state or {}).get("status") == DONE
            and done_from is not None
            and done_to is not None
            and done_from <= lo
            and done_to >= hi
        ):
            run.add(datasets_skipped=1)
            continue
        run.note(dataset=ref.label)
        run.heartbeat(force=True)
        path, raw_document_id = _dataset_file(ctx, run, ref, force)
        run.note(stage=f"loading {ref.label}")
        result = _load_dataset(ctx, run, path, raw_document_id, start=lo, end=hi, replace=force)
        with ctx.sessions() as session:
            put_state(
                session,
                SOURCE,
                key,
                {
                    "status": DONE,
                    "from": lo.isoformat(),
                    "to": hi.isoformat(),
                    "raw_document_id": raw_document_id,
                    "inserted": result.inserted,
                    "replaced": result.replaced,
                    "skipped": result.skipped,
                    "rows": result.rows,
                },
            )
            through = _state_date(get_state(session, SOURCE, "datasets"), "through")
            if through is None or hi > through:
                put_state(session, SOURCE, "datasets", {"through": hi.isoformat()})
            session.commit()
        run.add(datasets_loaded=1)
        logger.info("loaded data set %s: %s", ref.label, result)
    return published_through


# --- pipelines -------------------------------------------------------------------------------


def _extend_coverage(ctx: SecContext, start: date) -> None:
    with ctx.sessions() as session:
        current = _state_date(get_state(session, SOURCE, "coverage"), "from")
        if current is None or start < current:
            put_state(session, SOURCE, "coverage", {"from": start.isoformat()})
        session.commit()


def backfill(
    ctx: SecContext,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    force: bool = False,
) -> None:
    """Load [start, end] (default: the configured start date to today): data sets first, then
    per-filing ingestion after the latest data set (ING-2, ING-9). Safe to interrupt and rerun."""
    today = ctx.today()
    start = start or ctx.settings.general.start_date
    end = min(end or today, today)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    published_through = backfill_datasets(ctx, run, start=start, end=end, force=force)
    tail_start = max(start, published_through + timedelta(days=1)) if published_through else start
    _extend_coverage(ctx, start)
    if tail_start <= end:
        run.note(stage=f"daily indexes from {tail_start}")
        discover_days(ctx, run, handler=HANDLER, start=tail_start, end=end)
        run.note(stage="fetching filings")
        process_pending(ctx, run, handlers=[HANDLER])


def is_bootstrapped(session: Session) -> bool:
    """True once a bootstrap or backfill has recorded what the per-filing pipeline covers."""
    return get_state(session, SOURCE, "coverage") is not None


def bootstrap(ctx: SecContext, run: Run, *, days: int = BOOTSTRAP_DAYS) -> None:
    """First run: the last ``days`` days, newest filings first, so the UI fills from the top."""
    today = ctx.today()
    start = max(ctx.settings.general.start_date, today - timedelta(days=days))
    discover_current(ctx, run, handler=HANDLER, feed_types=FEED_TYPES, max_pages=FEED_MAX_PAGES)
    discover_days(ctx, run, handler=HANDLER, start=start, end=today)
    process_pending(ctx, run, handlers=[HANDLER], newest_first=True, since=start)
    _extend_coverage(ctx, start)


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
        coverage = _state_date(get_state(session, SOURCE, "coverage"), "from")
        through = _state_date(get_state(session, SOURCE, "datasets"), "through")
        session.commit()
    run.add(requeued=requeued)
    start = coverage or today - timedelta(days=NIGHTLY_DEFAULT_DAYS)
    if through is not None:
        start = max(start, through + timedelta(days=1))
    start = max(start, ctx.settings.general.start_date)
    discover_days(ctx, run, handler=HANDLER, start=start, end=today)
    process_pending(ctx, run, handlers=[HANDLER])


@dataclass(frozen=True)
class _Reparse:
    accession: str
    raw_document_id: int


def _reparse_candidates(
    session: Session, *, accessions: list[str] | None, failed: bool, outdated: bool
) -> list[_Reparse]:
    found: dict[str, int] = {}
    failures = select(ParseError.document_key, ParseError.raw_document_id).where(
        ParseError.source == SOURCE,
        ParseError.resolved_at.is_(None),
        ParseError.stage.in_(["parse", "load"]),
        ParseError.raw_document_id.is_not(None),
    )
    filings = select(Filing.accession, Filing.raw_document_id).where(
        Filing.source == "sec", Filing.dataset == "edgar", Filing.raw_document_id.is_not(None)
    )
    if failed:
        found.update(session.execute(failures).all())
    if outdated:
        found.update(session.execute(filings.where(Filing.parser_version != PARSER_VERSION)).all())
    if accessions:
        found.update(session.execute(filings.where(Filing.accession.in_(accessions))).all())
        found.update(session.execute(failures.where(ParseError.document_key.in_(accessions))).all())
    return [_Reparse(acc, doc) for acc, doc in sorted(found.items())]


def reparse(
    ctx: SecContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Parse archived submissions again, without downloading (ING-5, ING-7).

    ``failed``: documents whose parse or load failed. ``outdated``: filings parsed by an older
    parser version. ``accessions``: specific filings.
    """
    with ctx.sessions() as session:
        candidates = _reparse_candidates(
            session, accessions=accessions, failed=failed, outdated=outdated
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
                    filing = parse_ownership_submission(content)
                    result = load_filings(
                        session, [filing], raw_document_ids={filing.accession: doc.id}, replace=True
                    )
            except PARSE_ERRORS as exc:
                stage, error = "parse", exc
            except Exception as exc:  # recorded per document; the run goes on (ING-7)
                stage, error = "load", exc
            else:
                resolve_failure(session, source=SOURCE, document_key=item.accession)
                entry = session.get(SecIndexEntry, item.accession)
                if entry is not None:
                    entry.status = DONE
                run.add(reparsed=1, rows=result.rows)
                session.commit()
                continue
            logger.warning("%s %s failed again: %s", item.accession, stage, error)
            record_failure(
                session,
                source=SOURCE,
                document_key=item.accession,
                stage=stage,
                error=error,
                url=doc.url,
                raw_document_id=doc.id,
                parser_version=PARSER_VERSION,
            )
            run.add(**{f"{stage}_failed": 1})
            session.commit()


def retry_failures(ctx: SecContext, run: Run, *, error_ids: Sequence[int] | None = None) -> None:
    """Retry unresolved failures now (ING-7), all of them or the given ``parse_error`` ids.

    Failed fetches are fetched again. Failed parses and loads are parsed again from the archived
    copy, without downloading.
    """
    with ctx.sessions() as session:
        stmt = select(ParseError.document_key, ParseError.stage, ParseError.raw_document_id).where(
            ParseError.source == SOURCE, ParseError.resolved_at.is_(None)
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
        process_pending(ctx, run, handlers=[HANDLER], accessions=refetch)
    if from_archive:
        reparse(ctx, run, accessions=from_archive, failed=False)
