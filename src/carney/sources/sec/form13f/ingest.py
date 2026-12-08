"""Form 13F ingestion pipelines (ING-1, ING-2, ING-9, NF-U1, 13F-1).

- ``backfill``: the 13F data sets for every period they cover from the start date, then
  per-filing ingestion (daily indexes) after the latest one (ING-9).
- ``bootstrap``: a backfill of the last ``form13f.bootstrap_months`` months, so a fresh install
  shows the last two quarters (NF-U1). Queued after the Form 3/4/5 bootstrap.
- ``hourly``: new filings from the latest-filings feed.
- ``nightly``: the daily indexes since the last pass, plus retries of failed fetches.
- ``reparse`` and ``retry_failures``: as for Forms 3/4/5 (ING-7).

Backfill, bootstrap and nightly end with a time-boxed CUSIP mapping step (ID-1) and a rebuild
of the quarters that changed (``derive``: changes quarter over quarter, unit checks), so new
holdings show up on the fund and company pages without another job.

Cursors (``source_state``, source ``sec-13f``): ``dataset:<label>`` per data set, ``datasets``
(last filing day covered by loaded data sets), ``daily-index:<date>`` per day read, and
``coverage`` (first day covered).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path

import httpx
from lxml import etree
from sqlalchemy.orm import Session

from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run, RunCancelled
from carney.net.openfigi import OpenFigiClient, OpenFigiError
from carney.net.sec import SecHttpError
from carney.sources.identifiers.mapping import map_cusips
from carney.sources.sec.context import SecContext
from carney.sources.sec.datasets import dataset_file
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.bulk import (
    DATASETS_PAGE,
    DatasetError,
    DatasetReader,
    DatasetRef,
    list_datasets,
)
from carney.sources.sec.form13f.loader import LoadResult, load_filings
from carney.sources.sec.form13f.model import FORMS_13F, PARSER_VERSION, Form13F
from carney.sources.sec.form13f.xml_parser import Form13FParseError, parse_13f_submission
from carney.sources.sec.queue import (
    DONE,
    FormHandler,
    discover_current,
    discover_days,
    process_pending,
    requeue_failed,
)
from carney.sources.sec.queue import reparse as queue_reparse
from carney.sources.sec.queue import retry_failures as queue_retry_failures
from carney.xmlsafe import UnsafeXmlError

logger = logging.getLogger(__name__)

SOURCE = "sec-13f"
#: Feed form types to poll. Amendments not listed under them are caught by the nightly pass.
FEED_TYPES = ("13F-HR", "13F-NT")
FEED_MAX_PAGES = 10
#: The hourly pass works only on recent filings; older backlog is the backfill's job.
HOURLY_LOOKBACK_DAYS = 3
#: Nightly pass when nothing says where per-filing coverage starts.
NIGHTLY_DEFAULT_DAYS = 7
#: Data set loads commit after this many filings or rows, whichever comes first.
BATCH_FILINGS = 2000
BATCH_ROWS = 50_000

PARSE_ERRORS: tuple[type[BaseException], ...] = (
    Form13FParseError,
    UnsafeXmlError,
    etree.XMLSyntaxError,
    ValueError,
)


def load_submission(
    session: Session, content: bytes, raw_document_id: int, *, replace: bool = False
) -> int:
    """Parse a full submission and load it; returns the number of rows stored."""
    filing = parse_13f_submission(content)
    result = load_filings(
        session, [filing], raw_document_ids={filing.accession: raw_document_id}, replace=replace
    )
    return result.rows


def reload_submission(session: Session, content: bytes, raw_document_id: int) -> int:
    """Load a submission again, replacing what an earlier parse stored."""
    return load_submission(session, content, raw_document_id, replace=True)


HANDLER = FormHandler(
    source=SOURCE,
    forms=FORMS_13F,
    load=load_submission,
    parse_errors=PARSE_ERRORS,
    parser_version=PARSER_VERSION,
    reload=reload_submission,
)


# --- data sets -------------------------------------------------------------------------------


def _state_date(state: dict | None, key: str) -> date | None:
    value = (state or {}).get(key)
    return date.fromisoformat(value) if value else None


def _batches(filings: Iterable[Form13F]) -> Iterator[list[Form13F]]:
    batch: list[Form13F] = []
    rows = 0
    for f in filings:
        batch.append(f)
        rows += len(f.holdings)
        if len(batch) >= BATCH_FILINGS or rows >= BATCH_ROWS:
            yield batch
            batch, rows = [], 0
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
    reader = DatasetReader(path)
    in_range = (f for f in reader.filings() if start <= f.filed_date <= end)
    known: dict[str, int] = {}
    for batch in _batches(in_range):
        with ctx.sessions() as session:
            result = load_filings(
                session,
                batch,
                raw_document_ids=dict.fromkeys((f.accession for f in batch), raw_document_id),
                replace=replace,
                known=known,
            )
            session.commit()
        result.filing_ids = {}  # not needed past the batch; ``known`` keeps the ids
        total.merge(result)
        run.add(
            inserted=result.inserted,
            replaced=result.replaced,
            skipped=result.skipped,
            rows=result.rows,
            amendment_groups=result.groups_resolved,
        )
        run.heartbeat()
    stats = reader.stats
    problems = {
        "malformed_lines": stats.malformed_lines,
        "orphan_rows": stats.orphan_rows,
        "bad_submissions": stats.bad_submissions,
        "split_filings": stats.split_filings,
        "continuation_skipped": total.continuation_skipped,
    }
    run.add(**{k: v for k, v in problems.items() if v})
    return total


def backfill_datasets(
    ctx: SecContext, run: Run, *, start: date, end: date, force: bool = False
) -> date | None:
    """Load every data set whose filing dates overlap [start, end]; returns the last day the
    published data sets cover (None if there are none), where per-filing work begins."""
    page = ctx.client.get(DATASETS_PAGE)
    if page is None:
        raise DatasetError(f"{DATASETS_PAGE} not found")
    refs = list_datasets(page.content.decode("utf-8", errors="replace"))
    if not refs:
        raise DatasetError("the data set page lists no 13F data sets (layout changed?)")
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
        logger.info("loaded 13F data set %s: %s", ref.label, result)
    return published_through


def _dataset_file(ctx: SecContext, run: Run, ref: DatasetRef, force: bool) -> tuple[Path, int]:
    return dataset_file(
        ctx,
        run,
        source=SOURCE,
        label=ref.label,
        url=ref.url,
        filename=f"{ref.label}_form13f.zip",
        force=force,
    )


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
    """Load 13F filings filed in [start, end] (default: the configured start date to today):
    data sets first, then per filing after the latest one (ING-2, ING-9). Safe to interrupt and
    rerun."""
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
        process_pending(ctx, run, handlers=[HANDLER], since=tail_start)
    map_new_cusips(ctx, run)
    rebuild_derived(ctx, run)


def map_new_cusips(ctx: SecContext, run: Run) -> None:
    """Map the CUSIPs of what was just loaded, time-boxed (``openfigi.max_minutes_per_run``).
    A failing OpenFIGI or SEC doesn't fail the load: the next run maps what is left."""
    run.note(stage="mapping CUSIPs")
    try:
        with ExitStack() as stack:
            figi = ctx.figi or stack.enter_context(
                OpenFigiClient.from_settings(ctx.settings, ctx.engine)
            )
            map_cusips(ctx, run, figi)
    except RunCancelled:
        raise
    except (OpenFigiError, SecHttpError, httpx.HTTPError) as exc:
        logger.warning("CUSIP mapping stopped: %s", exc)
        run.note(cusip_mapping_error=str(exc)[:500])


def rebuild_derived(
    ctx: SecContext,
    run: Run,
    *,
    quarters: Sequence[date] | None = None,
    everything: bool = False,
) -> None:
    """Rebuild the derived tables of quarters that changed (or the given ones, or all): changes
    quarter over quarter, unit checks, splits (13F-5, NF-R2). Skipped when another process is
    rebuilding: it picks up what this run changed."""
    try:
        rebuilt = derive.rebuild(
            ctx.sessions, ctx.engine, run, quarters=quarters, everything=everything
        )
    except derive.RebuildBusyError:
        run.note(rebuild="skipped: another rebuild is running")
        return
    run.note(stage="done", quarters_rebuilt_now=rebuilt)


def is_bootstrapped(session: Session) -> bool:
    """True once a bootstrap or backfill has recorded what it covers."""
    return get_state(session, SOURCE, "coverage") is not None


def bootstrap_start(today: date, months: int) -> date:
    """``months`` calendar months before ``today`` (clamped to the end of shorter months)."""
    month_index = today.year * 12 + today.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    for day in range(today.day, 0, -1):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise AssertionError("unreachable")


def bootstrap(ctx: SecContext, run: Run, *, months: int | None = None) -> None:
    """First run: the filings of the last few months, which hold the last two quarters."""
    months = months or ctx.settings.form13f.bootstrap_months
    start = max(ctx.settings.general.start_date, bootstrap_start(ctx.today(), months))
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
    map_new_cusips(ctx, run)
    rebuild_derived(ctx, run)


def reparse(
    ctx: SecContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Parse archived 13F filings again, without downloading (ING-5, ING-7)."""
    queue_reparse(
        ctx, run, handler=HANDLER, accessions=accessions, failed=failed, outdated=outdated
    )


def retry_failures(ctx: SecContext, run: Run, *, error_ids: Sequence[int] | None = None) -> None:
    """Retry unresolved 13F failures now (ING-7): fetch again, or parse the archived copy."""
    queue_retry_failures(ctx, run, handler=HANDLER, error_ids=error_ids)
