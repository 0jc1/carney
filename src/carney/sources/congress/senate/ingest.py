"""Senate PTRs (CG-1, CG-2, CG-4) from the eFD search, through the shared pipeline.

- ``discover`` lists the PTRs received between two dates and queues them.
- The shared pipeline fetches each report page, archives it, reads it (``read_report``) and loads
  it. Electronic reports are parsed (``senate/html.py``); scanned ones are loaded without rows as
  unparsed, with their page count (CG-4).
- ``daily`` searches the days since the last search (with a week's overlap: reports can be
  listed late), ``backfill`` every year from ``start_date``, ``bootstrap`` this year.

When the eFD refuses access (from some networks it answers every scripted request with 403), or
answers with a page this flow doesn't expect, the run stops there and records why in
``source_state`` ("access"): the status page shows the Senate as off, with the reason. The next
daily run asks once more; nothing works around a refusal (NF-C2).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, timedelta

from sqlalchemy.orm import Session

from carney.db.models import CongressIndexEntry
from carney.db.models.congress import FAILED, PARSED, SENATE, UNPARSED
from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.sources.congress import members, pipeline
from carney.sources.congress.context import CongressContext
from carney.sources.congress.model import Report
from carney.sources.congress.pipeline import SiteUnavailableError, map_assets
from carney.sources.congress.senate.efd import (
    PAPER,
    Listed,
    SenateSession,
    SenateUnavailableError,
)
from carney.sources.congress.senate.html import (
    MAX_BYTES,
    PARSER_VERSION,
    SenateParseError,
    paper_pages,
    parse_senate_ptr,
)

logger = logging.getLogger(__name__)

SOURCE = "congress-senate"
FILING_SOURCE = SENATE
DATASET = "senate-efd"
SCANNED = "scanned paper report"
#: Days searched again on each daily run: reports can appear a few days after they're received.
OVERLAP_DAYS = 7
#: The first daily run (no search yet) looks this far back.
FIRST_DAYS = 30


def is_bootstrapped(session: Session) -> bool:
    return get_state(session, SOURCE, "coverage") is not None


def access(session: Session) -> dict | None:
    """Whether the eFD let carney in last time: {"ok", "reason", "checked_at"}."""
    return get_state(session, SOURCE, "access")


def _record_access(ctx: CongressContext, ok: bool, reason: str | None = None) -> None:
    with ctx.sessions() as session:
        put_state(
            session,
            SOURCE,
            "access",
            {"ok": ok, "reason": reason, "checked_at": ctx.now().isoformat(timespec="seconds")},
        )
        session.commit()


# --- reading ------------------------------------------------------------------------------------


def read_report(entry: CongressIndexEntry, content: bytes) -> tuple[Report, Exception | None]:
    """What a report page says, as a report to load; with the parse error when unreadable."""
    report = Report(
        source=FILING_SOURCE,
        doc_id=entry.doc_id,
        dataset=DATASET,
        filed_date=entry.filing_date,
        url=entry.url,
        kind=entry.kind,
        chamber=SENATE,
        filer_last=entry.filer_last,
        filer_first=entry.filer_first,
        filer_name=entry.filer_name,
        state_dst=entry.state_dst,
        parse_status=PARSED,
    )
    try:
        if entry.kind == PAPER:
            report.parse_status, report.unparsed_reason = UNPARSED, SCANNED
            report.pages = paper_pages(content) or None
            return report, None
        ptr = parse_senate_ptr(content)
    except SenateParseError as exc:
        report.parse_status, report.unparsed_reason = FAILED, f"could not be read: {exc}"
        return report, exc
    report.rows, report.amendment = ptr.rows, ptr.amendment
    return report, None


def chamber(efd: SenateSession) -> pipeline.Chamber:
    return pipeline.Chamber(
        source=SOURCE,
        filing_source=FILING_SOURCE,
        label="the Senate eFD",
        parser_version=PARSER_VERSION,
        max_bytes=MAX_BYTES,
        read=read_report,
        fetch=lambda ctx, url, max_bytes: efd.fetch(url, max_bytes),
    )


# --- discovery ----------------------------------------------------------------------------------


def _entry(listed: Listed) -> dict:
    return {
        "doc_id": listed.doc_id,
        "kind": listed.kind,
        "filer_last": listed.last_name,
        "filer_first": listed.first_name,
        "filer_name": listed.name,
        "state_dst": None,
        "filing_date": listed.received,
        "url": listed.url,
        "extra": {"office": listed.office},
    }


def discover(ctx: CongressContext, run: Run, efd: SenateSession, start: date, end: date) -> int:
    """Queue the PTRs received between two dates; returns how many were new."""
    listed = efd.listed(start, end)
    with ctx.sessions() as session:
        new = pipeline.queue_entries(session, chamber(efd), (_entry(item) for item in listed))
        session.commit()
    run.add(indexed=len(listed), queued=new)
    return new


def _years(start: date, end: date) -> list[tuple[date, date]]:
    """Calendar-year windows from ``start`` to ``end``."""
    return [
        (max(start, date(year, 1, 1)), min(end, date(year, 12, 31)))
        for year in range(start.year, end.year + 1)
    ]


# --- pipelines ----------------------------------------------------------------------------------


def _guarded(ctx: CongressContext, run: Run, body: Callable[[SenateSession], None]) -> None:
    """Run ``body`` with an agreed eFD session; when the eFD refuses, stop and record why."""
    efd = SenateSession(ctx.senate)
    try:
        body(efd)
    except (SenateUnavailableError, SiteUnavailableError) as exc:
        if isinstance(exc, SiteUnavailableError) and not exc.refused:
            raise
        reason = str(exc)
        logger.warning("Senate source off: %s", reason)
        _record_access(ctx, False, reason)
        run.note(senate_off=reason)
        return
    _record_access(ctx, True)


def daily(ctx: CongressContext, run: Run) -> None:
    """The PTRs received since the last search (a week's overlap), then every queued one."""
    members.refresh_if_stale(ctx, run)
    today = ctx.today()
    with ctx.sessions() as session:
        state = get_state(session, SOURCE, "searched") or {}
    through = date.fromisoformat(state["through"]) if state.get("through") else None
    start = through - timedelta(days=OVERLAP_DAYS) if through else today - timedelta(FIRST_DAYS)

    def body(efd: SenateSession) -> None:
        discover(ctx, run, efd, start, today)
        with ctx.sessions() as session:
            put_state(session, SOURCE, "searched", {"through": today.isoformat()})
            session.commit()
        pipeline.process_pending(ctx, chamber(efd), run)
        map_assets(ctx, run)

    _guarded(ctx, run, body)


def backfill(
    ctx: CongressContext,
    run: Run,
    *,
    start: date | None = None,
    end: date | None = None,
    force: bool = False,
) -> None:
    """Every PTR received from ``start`` (default ``start_date``); ``force`` fetches reports
    already loaded again."""
    members.refresh_if_stale(ctx, run)
    start = start or ctx.settings.general.start_date
    end = end or ctx.today()

    def body(efd: SenateSession) -> None:
        for first, last in _years(start, end):
            run.note(year=first.year)
            discover(ctx, run, efd, first, last)
            run.heartbeat()
        if force:
            pipeline.requeue(ctx, chamber(efd), start=start, end=end)
        pipeline.process_pending(ctx, chamber(efd), run, start=start, end=end)
        map_assets(ctx, run)
        pipeline.covered_from(ctx, chamber(efd), start)

    _guarded(ctx, run, body)


def bootstrap(ctx: CongressContext, run: Run, *, years: int | None = None) -> None:
    """First start: members, then the PTRs of this year (and ``bootstrap_years`` before)."""
    members.refresh_if_stale(ctx, run)
    back = ctx.settings.congress.bootstrap_years if years is None else years
    today = ctx.today()
    first = date(today.year - back, 1, 1)

    def body(efd: SenateSession) -> None:
        for start, end in _years(first, today):
            discover(ctx, run, efd, start, end)
        pipeline.process_pending(ctx, chamber(efd), run, start=first)
        map_assets(ctx, run)
        pipeline.covered_from(ctx, chamber(efd), first)
        with ctx.sessions() as session:
            put_state(session, SOURCE, "searched", {"through": today.isoformat()})
            session.commit()

    _guarded(ctx, run, body)


def reparse(
    ctx: CongressContext,
    run: Run,
    *,
    accessions: list[str] | None = None,
    failed: bool = True,
    outdated: bool = False,
) -> None:
    """Read archived report pages again (no requests to the eFD)."""
    pipeline.reparse(
        ctx,
        chamber(SenateSession(ctx.senate)),
        run,
        accessions=accessions,
        failed=failed,
        outdated=outdated,
    )


def retry_failures(ctx: CongressContext, run: Run, *, error_ids: list[int] | None = None) -> None:
    """Retry unresolved failures now: fetch failures are fetched again, the rest re-read."""
    _guarded(
        ctx,
        run,
        lambda efd: pipeline.retry_failures(ctx, chamber(efd), run, error_ids=error_ids),
    )


#: The CLI's "latest" and "catch-up" both mean the daily pass for Congress sources.
hourly = nightly = daily
