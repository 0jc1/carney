"""Ingestion status and control (ING-7, ING-10, ING-11, UI-10, NF-R3).

Jobs are queued on the request's own database connection (``defer_in``), so the API needs no
job-queue pool; a running worker picks them up.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, HTTPException, Path, Query, Request, Response
from procrastinate.exceptions import AlreadyEnqueued
from pydantic import BaseModel, Field
from sqlalchemy import select

from carney.api.deps import DbSession, SettingsDep
from carney.api.schemas import SourceFreshness
from carney.db.models import IngestRun, ParseError
from carney.ingest.runs import request_cancel
from carney.jobs.app import defer_in
from carney.queries import status as queries
from carney.sources.prices.tickers import sec_symbol
from carney.sources.sec.form13f.model import quarter_end

router = APIRouter(tags=["status"])


@router.get("/freshness", response_model=list[SourceFreshness])
def freshness(db: DbSession) -> list[SourceFreshness]:
    """Latest public date ingested and last successful run, per source (UI-10)."""
    return [
        SourceFreshness(
            source=f.source.name,
            label=f.source.label,
            latest_public_date=f.latest_public_date,
            last_success_at=f.last_success_at,
            running=f.running,
        )
        for f in queries.freshness(db)
    ]


class Run(BaseModel):
    id: int
    source: str
    #: backfill | bootstrap | hourly | nightly | reparse | retry | update
    kind: str
    #: running | cancelling | succeeded | failed | cancelled
    status: str
    #: schedule | startup | cli | ui
    triggered_by: str
    params: dict[str, Any]
    #: Counters, e.g. loaded, rows, fetch_failed; plus the current ``stage`` while running.
    stats: dict[str, Any]
    error: str | None
    job_id: int | None
    started_at: datetime
    heartbeat_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def of(cls, run: IngestRun) -> Run:
        return cls.model_validate(run, from_attributes=True)


class Coverage(BaseModel):
    #: Configured first day of history.
    start_date: date
    #: Last day loaded from the quarterly data sets.
    datasets_through: date | None
    #: First day the per-filing pipeline covers.
    per_filing_from: date | None


class SourceStatus(BaseModel):
    source: str
    label: str
    latest_public_date: date | None
    last_success: Run | None
    last_run: Run | None
    running: list[Run]
    coverage: Coverage
    #: filings, transactions, holdings, issuers, insiders; for Congress also parsed, unparsed,
    #: failed, late, manual_rows, members, unmatched_filers and electronic_parsed_permille
    counts: dict[str, int]
    #: Unresolved failures by stage: fetch | parse | load
    errors: dict[str, int]
    #: Per-filing queue entries by status: pending | done | failed | skipped
    queue: dict[str, int]
    #: Rows failing a data-quality check, by flag (NF-R3)
    flags: dict[str, int]
    #: Why the source isn't loading, when it isn't (a Congress source off in settings, or
    #: refused by its site).
    notice: str | None = None


class Job(BaseModel):
    id: int
    task_name: str
    #: todo | doing | succeeded | failed | cancelled | aborted
    status: str
    queue: str
    args: dict[str, Any]
    attempts: int
    abort_requested: bool
    scheduled_at: datetime | None
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    #: The ingest run this job recorded, once started.
    run_id: int | None


class Worker(BaseModel):
    id: int
    last_heartbeat: datetime


class PriceStatus(BaseModel):
    """Daily prices (PX-1 to PX-4)."""

    #: Latest day with prices.
    latest_date: date | None
    last_success: Run | None
    last_run: Run | None
    running: list[Run]
    #: securities, listed, with_prices, no_data (no provider has any: PX-4), failing (last
    #: attempt failed), mismatched (prices disagree with the filings: NF-R3)
    counts: dict[str, int]
    #: Series by the provider that supplied their latest bars (PX-3)
    providers: dict[str, int]
    #: Suspicious bars by flag: nonpositive | inconsistent | jump | gap (PX-3)
    flags: dict[str, int]
    #: Filings' open-market prices compared with the day's trading range (NF-R3)
    trades_checked: int
    #: ... and how many fell outside it
    trades_off: int


class CusipCoverage(BaseModel):
    #: The latest quarter whose filing deadline has passed.
    quarter: date
    #: Its long value in dollars (shares and principal, no options) ...
    value: int
    #: ... the part whose CUSIP has a ticker ...
    mapped: int
    #: ... and the part linked to a priced security.
    linked: int
    #: When this was measured (the end of the last mapping run).
    at: datetime


class CusipStatus(BaseModel):
    """CUSIP -> ticker mapping for 13F holdings (ID-1 to ID-4)."""

    last_success: Run | None
    last_run: Run | None
    running: list[Run]
    #: CUSIPs by status: pending | mapped | unlisted | not_found | invalid
    counts: dict[str, int]
    #: Mapped by name, or to a ticker whose company could not be confirmed.
    low_confidence: int
    overrides: int
    coverage: CusipCoverage | None
    #: Whether an OpenFIGI API key is configured (100 times the throughput).
    openfigi_key: bool


class Status(BaseModel):
    sources: list[SourceStatus]
    prices: PriceStatus
    cusips: CusipStatus
    #: Registered job workers, most recent heartbeat first.
    workers: list[Worker]
    #: Queued and running jobs.
    jobs: list[Job]


def _job(info: queries.JobInfo) -> Job:
    return Job.model_validate(info, from_attributes=True)


def _notice(db: DbSession, settings, source: queries.SourceInfo) -> str | None:
    if source is queries.SCHEDULE13:
        if not settings.schedule13.enabled:
            return "Off in settings (schedule13.enabled): only jobs queued by hand run."
        return (
            "Scheduled passes load new filings; history before the first start is a separate "
            "backfill (no bulk data set exists, so it fetches each filing: hours for years). "
            "Filings before December 2024 are read best-effort from text; see the confidence "
            "counts."
        )
    if source is queries.FORM144:
        if not settings.form144.enabled:
            return "Off in settings (form144.enabled): only jobs queued by hand run."
        return (
            "Form 144 has been filed electronically only since April 2023, so notices start "
            "then. History before the first start is a separate backfill (hours of fetching)."
        )
    if source.name not in queries.CONGRESS_SOURCES:
        return None
    congress = settings.congress
    enabled = congress.enabled and getattr(congress, source.filing_source)
    return queries.congress_notice(db, source, enabled=enabled)


@router.get("/status", response_model=Status)
def status(db: DbSession, settings: SettingsDep) -> Status:
    """Per source: last runs, coverage, counts, errors, queue and flags; and the job queue
    (ING-10)."""
    sources = []
    for source in queries.SOURCES.values():
        s = queries.source_status(db, source, start_date=settings.general.start_date)
        sources.append(
            SourceStatus(
                source=source.name,
                label=source.label,
                latest_public_date=s.latest_public_date,
                last_success=Run.of(s.last_success) if s.last_success else None,
                last_run=Run.of(s.last_run) if s.last_run else None,
                running=[Run.of(run) for run in s.running],
                coverage=Coverage(**s.coverage),
                counts=s.counts,
                errors=s.errors,
                queue=s.queue,
                flags=s.flags,
                notice=_notice(db, settings, source),
            )
        )
    p = queries.price_status(db)
    c = queries.cusip_status(db)
    return Status(
        cusips=CusipStatus(
            last_success=Run.of(c.last_success) if c.last_success else None,
            last_run=Run.of(c.last_run) if c.last_run else None,
            running=[Run.of(run) for run in c.running],
            counts=c.counts,
            low_confidence=c.low_confidence,
            overrides=c.overrides,
            coverage=CusipCoverage(**c.coverage) if c.coverage else None,
            openfigi_key=settings.openfigi.api_key is not None,
        ),
        sources=sources,
        prices=PriceStatus(
            latest_date=p.latest_date,
            last_success=Run.of(p.last_success) if p.last_success else None,
            last_run=Run.of(p.last_run) if p.last_run else None,
            running=[Run.of(run) for run in p.running],
            counts=p.counts,
            providers=p.providers,
            flags=p.flags,
            trades_checked=p.trades_checked,
            trades_off=p.trades_off,
        ),
        workers=[Worker(id=w.id, last_heartbeat=w.last_heartbeat) for w in queries.workers(db)],
        jobs=[_job(info) for info in queries.list_jobs(db, active=True)],
    )


class RunPage(BaseModel):
    items: list[Run]
    #: Pass as ``before_id`` for older runs; null when there are none.
    next_before_id: int | None


@router.get("/runs", response_model=RunPage)
def runs(
    db: DbSession,
    source: str | None = None,
    status: str | None = None,
    before_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RunPage:
    """Ingestion runs, newest first."""
    found = queries.list_runs(
        db, source=source, status=status, before_id=before_id, limit=limit + 1
    )
    more = len(found) > limit
    found = found[:limit]
    return RunPage(
        items=[Run.of(run) for run in found], next_before_id=found[-1].id if more else None
    )


@router.get("/runs/{run_id}", response_model=Run)
def run_detail(db: DbSession, run_id: int) -> Run:
    run = db.get(IngestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="No such run")
    return Run.of(run)


@router.post("/runs/{run_id}/cancel", status_code=204)
def cancel_run(request: Request, run_id: int) -> Response:
    """Ask a running run to stop at its next heartbeat; running it again resumes it."""
    if not request_cancel(request.app.state.engine, run_id):
        raise HTTPException(status_code=409, detail="This run is not running")
    return Response(status_code=204)


class Failure(BaseModel):
    """A document that failed to fetch, parse or load (ING-7)."""

    id: int
    source: str
    #: Accession number or source document id.
    document_key: str
    url: str | None
    #: fetch | parse | load
    stage: str
    error_type: str
    message: str
    parser_version: str | None
    attempts: int
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None
    #: The fetched document is archived, so it can be parsed again without downloading.
    archived: bool

    @classmethod
    def of(cls, error: ParseError) -> Failure:
        return cls(
            **{
                name: getattr(error, name)
                for name in cls.model_fields
                if name not in {"archived", "detail"}
            },
            archived=error.raw_document_id is not None,
        )


class FailureDetail(Failure):
    #: Traceback.
    detail: str | None

    @classmethod
    def of(cls, error: ParseError) -> FailureDetail:
        return cls(**Failure.of(error).model_dump(), detail=error.detail)


class FailurePage(BaseModel):
    items: list[Failure]
    next_before_id: int | None


@router.get("/failures", response_model=FailurePage)
def failures(
    db: DbSession,
    source: str | None = None,
    stage: Literal["fetch", "parse", "load"] | None = None,
    resolved: bool = False,
    before_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> FailurePage:
    """Failed documents, newest first: unresolved ones, or resolved ones."""
    found = queries.list_errors(
        db, source=source, stage=stage, resolved=resolved, before_id=before_id, limit=limit + 1
    )
    more = len(found) > limit
    found = found[:limit]
    return FailurePage(
        items=[Failure.of(e) for e in found], next_before_id=found[-1].id if more else None
    )


@router.get("/failures/{failure_id}", response_model=FailureDetail)
def failure_detail(db: DbSession, failure_id: int) -> FailureDetail:
    error = db.get(ParseError, failure_id)
    if error is None:
        raise HTTPException(status_code=404, detail="No such failure")
    return FailureDetail.of(error)


@router.get("/jobs", response_model=list[Job])
def jobs(
    db: DbSession,
    active: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> list[Job]:
    """Jobs in the queue, newest first (``active``: only queued and running ones)."""
    return [_job(info) for info in queries.list_jobs(db, active=active, limit=limit)]


class InsiderLatest(BaseModel):
    """Read EDGAR's latest-filings feed and load new Forms 3/4/5 (the hourly job)."""

    job: Literal["insider-latest"]


class InsiderCatchUp(BaseModel):
    """Read the daily indexes since the last pass and load what's missing (the nightly job)."""

    job: Literal["insider-catch-up"]


class InsiderBootstrap(BaseModel):
    """Load the last 30 days, newest first (done automatically on first start)."""

    job: Literal["insider-bootstrap"]


class InsiderBackfill(BaseModel):
    """Load history from the quarterly data sets, then per filing after the latest one."""

    job: Literal["insider-backfill"]
    since: date | None = None
    until: date | None = None
    #: Reload quarters already loaded, replacing their rows.
    force: bool = False


class InsiderReparse(BaseModel):
    """Parse archived filings again, without downloading them."""

    job: Literal["insider-reparse"]
    #: Documents whose parse or load failed.
    failed: bool = True
    #: Filings parsed by an older parser version.
    outdated: bool = False


class InsiderRetry(BaseModel):
    """Retry failures now: fetch again, or parse the archived copy again."""

    job: Literal["insider-retry"]
    #: Failure ids; all unresolved failures when omitted.
    failure_ids: list[int] | None = None


class Form13FLatest(BaseModel):
    """Read EDGAR's latest-filings feed and load new 13F filings (the hourly job)."""

    job: Literal["form13f-latest"]


class Form13FCatchUp(BaseModel):
    """Read the daily indexes since the last pass and load missing 13F filings (the nightly
    job)."""

    job: Literal["form13f-catch-up"]


class Form13FBootstrap(BaseModel):
    """Load the 13F filings of the last few months: the last two quarters (done automatically
    on first start)."""

    job: Literal["form13f-bootstrap"]
    #: Months back; ``form13f.bootstrap_months`` when omitted.
    months: Annotated[int, Field(ge=1, le=60)] | None = None


class Form13FBackfill(BaseModel):
    """Load 13F history from the SEC's data sets, then per filing after the latest one."""

    job: Literal["form13f-backfill"]
    since: date | None = None
    until: date | None = None
    #: Reload data sets already loaded, replacing their filings.
    force: bool = False


class Form13FReparse(BaseModel):
    """Parse archived 13F filings again, without downloading them."""

    job: Literal["form13f-reparse"]
    failed: bool = True
    outdated: bool = False


class Form13FRetry(BaseModel):
    """Retry 13F failures now: fetch again, or parse the archived copy again."""

    job: Literal["form13f-retry"]
    failure_ids: list[int] | None = None


class Form13FRebuild(BaseModel):
    """Rebuild the derived 13F tables (changes, unit checks, summaries): the quarters that
    changed, the given ones, or every one (the 13F jobs do this after loading)."""

    job: Literal["form13f-rebuild"]
    #: Quarter ends (any day of a quarter works).
    quarters: list[date] | None = None
    everything: bool = False


class Schedule13Latest(BaseModel):
    """Read EDGAR's latest-filings feed and load new 13D and 13G filings (the hourly job)."""

    job: Literal["schedule13-latest"]


class Schedule13CatchUp(BaseModel):
    """Read the daily indexes since the last pass and load missing 13D and 13G filings (the
    nightly job)."""

    job: Literal["schedule13-catch-up"]


class Schedule13Bootstrap(BaseModel):
    """Load the 13D and 13G filings of the last few months (done automatically on first
    start)."""

    job: Literal["schedule13-bootstrap"]
    #: Days back; ``schedule13.bootstrap_days`` when omitted.
    days: Annotated[int, Field(ge=1, le=730)] | None = None


class Schedule13Backfill(BaseModel):
    """Load 13D and 13G history from the daily indexes, filing by filing: about 25,000 filings
    a year, so hours of fetching."""

    job: Literal["schedule13-backfill"]
    since: date | None = None
    until: date | None = None


class Schedule13Reparse(BaseModel):
    """Parse archived 13D and 13G filings again, without downloading them."""

    job: Literal["schedule13-reparse"]
    failed: bool = True
    outdated: bool = False


class Schedule13Retry(BaseModel):
    """Retry 13D and 13G failures now: fetch again, or parse the archived copy again."""

    job: Literal["schedule13-retry"]
    failure_ids: list[int] | None = None


class Form144Latest(BaseModel):
    """Read EDGAR's latest-filings feed and load new Form 144 notices (the hourly job)."""

    job: Literal["form144-latest"]


class Form144CatchUp(BaseModel):
    """Read the daily indexes since the last pass and load missing Form 144 notices (the
    nightly job)."""

    job: Literal["form144-catch-up"]


class Form144Bootstrap(BaseModel):
    """Load the Form 144 notices of the last few months (done automatically on first start)."""

    job: Literal["form144-bootstrap"]
    #: Days back; ``form144.bootstrap_days`` when omitted.
    days: Annotated[int, Field(ge=1, le=730)] | None = None


class Form144Backfill(BaseModel):
    """Load Form 144 history (electronic since April 2023) from the daily indexes, notice by
    notice: about 30,000 a year, so hours of fetching."""

    job: Literal["form144-backfill"]
    since: date | None = None
    until: date | None = None


class Form144Reparse(BaseModel):
    """Parse archived Form 144 notices again, without downloading them."""

    job: Literal["form144-reparse"]
    failed: bool = True
    outdated: bool = False


class Form144Retry(BaseModel):
    """Retry Form 144 failures now: fetch again, or parse the archived copy again."""

    job: Literal["form144-retry"]
    failure_ids: list[int] | None = None


class CusipsMap(BaseModel):
    """Map 13F CUSIPs to tickers: pending ones, most valuable first (the 13F jobs do this too)."""

    job: Literal["cusips-map"]
    #: Ask OpenFIGI again about CUSIPs it didn't know.
    retry_not_found: bool = False
    #: Only these CUSIPs, looked up again.
    cusips: list[str] | None = None


class HouseLatest(BaseModel):
    """Read this year's House index and load new PTRs (the daily job)."""

    job: Literal["house-latest"]


class HouseBootstrap(BaseModel):
    """Load members and this year's House PTRs (done automatically on first start)."""

    job: Literal["house-bootstrap"]


class HouseBackfill(BaseModel):
    """Load House PTRs from every year's index since the start date."""

    job: Literal["house-backfill"]
    since: date | None = None
    until: date | None = None
    #: Fetch reports already loaded again.
    force: bool = False


class HouseReparse(BaseModel):
    """Read archived House PTRs again, without downloading them."""

    job: Literal["house-reparse"]
    failed: bool = True
    outdated: bool = False


class HouseRetry(BaseModel):
    """Retry House PTR failures now: fetch again, or read the archived copy again."""

    job: Literal["house-retry"]
    failure_ids: list[int] | None = None


class SenateLatest(BaseModel):
    """Search the Senate eFD since the last search and load new PTRs (the daily job)."""

    job: Literal["senate-latest"]


class SenateBootstrap(BaseModel):
    """Load this year's Senate PTRs."""

    job: Literal["senate-bootstrap"]


class SenateBackfill(BaseModel):
    """Load Senate PTRs from the eFD search, year by year since the start date."""

    job: Literal["senate-backfill"]
    since: date | None = None
    until: date | None = None
    force: bool = False


class SenateReparse(BaseModel):
    """Read archived Senate report pages again (no requests to the eFD)."""

    job: Literal["senate-reparse"]
    failed: bool = True
    outdated: bool = False


class SenateRetry(BaseModel):
    """Retry Senate PTR failures now."""

    job: Literal["senate-retry"]
    failure_ids: list[int] | None = None


class CongressMembers(BaseModel):
    """Load members of Congress, their terms and committees (the daily jobs do it weekly)."""

    job: Literal["congress-members"]


class Retry(BaseModel):
    """Retry failures of any source now: one job per source the failures belong to."""

    job: Literal["retry"]
    #: Failure ids; all unresolved failures when omitted.
    failure_ids: list[int] | None = None


class PricesUpdate(BaseModel):
    """Fetch daily prices: every due security, or the given tickers (the nightly job)."""

    job: Literal["prices-update"]
    tickers: list[str] | None = None
    #: Fetch whole histories again, replacing them.
    full: bool = False


JobRequest = Annotated[
    InsiderLatest
    | InsiderCatchUp
    | InsiderBootstrap
    | InsiderBackfill
    | InsiderReparse
    | InsiderRetry
    | Form13FLatest
    | Form13FCatchUp
    | Form13FBootstrap
    | Form13FBackfill
    | Form13FReparse
    | Form13FRetry
    | Form13FRebuild
    | CusipsMap
    | Schedule13Latest
    | Schedule13CatchUp
    | Schedule13Bootstrap
    | Schedule13Backfill
    | Schedule13Reparse
    | Schedule13Retry
    | Form144Latest
    | Form144CatchUp
    | Form144Bootstrap
    | Form144Backfill
    | Form144Reparse
    | Form144Retry
    | HouseLatest
    | HouseBootstrap
    | HouseBackfill
    | HouseReparse
    | HouseRetry
    | SenateLatest
    | SenateBootstrap
    | SenateBackfill
    | SenateReparse
    | SenateRetry
    | CongressMembers
    | Retry
    | PricesUpdate,
    Field(discriminator="job"),
]


#: The retry task of each source that records failures (``parse_error.source``).
RETRY_TASKS = {
    "sec-insider": "carney.sec.insider_retry",
    "sec-13f": "carney.sec.form13f_retry",
    "sec-13dg": "carney.sec.schedule13_retry",
    "sec-144": "carney.sec.form144_retry",
    "congress-house": "carney.congress.house_retry",
    "congress-senate": "carney.congress.senate_retry",
}


def _backfill_args(since: date | None, until: date | None, force: bool) -> dict[str, Any]:
    return {
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "force": force,
    }


def _task_call(request: BaseModel) -> tuple[str, dict[str, Any]]:
    match request:
        case InsiderLatest():
            return "carney.sec.insider_hourly", {}
        case InsiderCatchUp():
            return "carney.sec.insider_nightly", {}
        case InsiderBootstrap():
            return "carney.sec.insider_bootstrap", {}
        case InsiderBackfill(since=since, until=until, force=force):
            return "carney.sec.insider_backfill", _backfill_args(since, until, force)
        case InsiderReparse(failed=failed, outdated=outdated):
            return "carney.sec.insider_reparse", {"failed": failed, "outdated": outdated}
        case InsiderRetry(failure_ids=ids):
            return "carney.sec.insider_retry", {"error_ids": ids}
        case Form13FLatest():
            return "carney.sec.form13f_hourly", {}
        case Form13FCatchUp():
            return "carney.sec.form13f_nightly", {}
        case Form13FBootstrap(months=months):
            return "carney.sec.form13f_bootstrap", {"months": months}
        case Form13FBackfill(since=since, until=until, force=force):
            return "carney.sec.form13f_backfill", _backfill_args(since, until, force)
        case Form13FReparse(failed=failed, outdated=outdated):
            return "carney.sec.form13f_reparse", {"failed": failed, "outdated": outdated}
        case Form13FRetry(failure_ids=ids):
            return "carney.sec.form13f_retry", {"error_ids": ids}
        case Form13FRebuild(quarters=quarters, everything=everything):
            return "carney.sec.form13f_rebuild", {
                "quarters": sorted({quarter_end(q).isoformat() for q in quarters})
                if quarters
                else None,
                "everything": everything,
            }
        case CusipsMap(retry_not_found=retry, cusips=cusips):
            return "carney.cusips.map", {
                "retry_not_found": retry,
                "cusips": [c.strip().upper() for c in cusips] if cusips else None,
            }
        case Schedule13Latest():
            return "carney.sec.schedule13_hourly", {}
        case Schedule13CatchUp():
            return "carney.sec.schedule13_nightly", {}
        case Schedule13Bootstrap(days=days):
            return "carney.sec.schedule13_bootstrap", {"days": days}
        case Schedule13Backfill(since=since, until=until):
            return "carney.sec.schedule13_backfill", _backfill_args(since, until, False)
        case Schedule13Reparse(failed=failed, outdated=outdated):
            return "carney.sec.schedule13_reparse", {"failed": failed, "outdated": outdated}
        case Schedule13Retry(failure_ids=ids):
            return "carney.sec.schedule13_retry", {"error_ids": ids}
        case Form144Latest():
            return "carney.sec.form144_hourly", {}
        case Form144CatchUp():
            return "carney.sec.form144_nightly", {}
        case Form144Bootstrap(days=days):
            return "carney.sec.form144_bootstrap", {"days": days}
        case Form144Backfill(since=since, until=until):
            return "carney.sec.form144_backfill", _backfill_args(since, until, False)
        case Form144Reparse(failed=failed, outdated=outdated):
            return "carney.sec.form144_reparse", {"failed": failed, "outdated": outdated}
        case Form144Retry(failure_ids=ids):
            return "carney.sec.form144_retry", {"error_ids": ids}
        case HouseLatest():
            return "carney.congress.house_daily", {}
        case HouseBootstrap():
            return "carney.congress.house_bootstrap", {}
        case HouseBackfill(since=since, until=until, force=force):
            return "carney.congress.house_backfill", _backfill_args(since, until, force)
        case HouseReparse(failed=failed, outdated=outdated):
            return "carney.congress.house_reparse", {"failed": failed, "outdated": outdated}
        case HouseRetry(failure_ids=ids):
            return "carney.congress.house_retry", {"error_ids": ids}
        case SenateLatest():
            return "carney.congress.senate_daily", {}
        case SenateBootstrap():
            return "carney.congress.senate_bootstrap", {}
        case SenateBackfill(since=since, until=until, force=force):
            return "carney.congress.senate_backfill", _backfill_args(since, until, force)
        case SenateReparse(failed=failed, outdated=outdated):
            return "carney.congress.senate_reparse", {"failed": failed, "outdated": outdated}
        case SenateRetry(failure_ids=ids):
            return "carney.congress.senate_retry", {"error_ids": ids}
        case CongressMembers():
            return "carney.congress.members", {}
        case PricesUpdate(tickers=tickers, full=full):
            symbols = [sec_symbol(t) for t in tickers] if tickers else None
            return "carney.prices.update", {"tickers": symbols, "full": full}
    raise ValueError(f"unknown job request {request!r}")


def _retry_calls(db: DbSession, ids: list[int] | None) -> list[tuple[str, dict[str, Any]]]:
    """One retry job per source of the given unresolved failures (all of them when None)."""
    stmt = select(ParseError.source, ParseError.id).where(ParseError.resolved_at.is_(None))
    if ids is not None:
        stmt = stmt.where(ParseError.id.in_(ids))
    by_source: dict[str, list[int]] = {}
    for source, error_id in db.execute(stmt.order_by(ParseError.id)):
        by_source.setdefault(source, []).append(error_id)
    return [
        (RETRY_TASKS[source], {"error_ids": found if ids is not None else None})
        for source, found in sorted(by_source.items())
        if source in RETRY_TASKS
    ]


class JobQueued(BaseModel):
    #: The first job queued.
    job_id: int
    #: Every job queued: a retry queues one per source.
    job_ids: list[int]


@router.post(
    "/jobs",
    response_model=JobQueued,
    status_code=201,
    responses={
        409: {"description": "The same job is already queued"},
        422: {"description": "Nothing to retry"},
    },
)
def queue_job(db: DbSession, request: Annotated[JobRequest, Body()]) -> JobQueued:
    """Queue an ingestion job (ING-11). A worker must be running to pick it up."""
    if isinstance(request, Retry):
        calls = _retry_calls(db, request.failure_ids)
        if not calls:
            raise HTTPException(status_code=422, detail="No unresolved failures to retry")
    else:
        calls = [_task_call(request)]
    job_ids = []
    for task_name, kwargs in calls:
        try:
            job_ids.append(defer_in(db, task_name, triggered_by="ui", **kwargs))
        except AlreadyEnqueued:
            continue
    if not job_ids:
        raise HTTPException(status_code=409, detail="This job is already queued")
    db.commit()
    return JobQueued(job_id=job_ids[0], job_ids=job_ids)


@router.post("/jobs/{job_id}/cancel", status_code=204)
def cancel_job(db: DbSession, job_id: Annotated[int, Path()]) -> Response:
    """Cancel a queued job, or ask a running one to stop at its next heartbeat."""
    if not queries.cancel_job(db, job_id):
        raise HTTPException(status_code=409, detail="This job is not queued or running")
    db.commit()
    return Response(status_code=204)
