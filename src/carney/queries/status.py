"""The status page (ING-7, ING-10, ING-11, UI-10, NF-R3): per-source runs, coverage, counts,
errors and data-quality flags, plus the job queue and its workers.

Job queue tables belong to procrastinate and are read with plain SQL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from carney.db.models import (
    CongressDocument,
    CongressIndexEntry,
    CongressTxn,
    CusipMap,
    CusipOverride,
    Filer,
    Filing,
    Filing13F,
    FilingOwner,
    IngestRun,
    InsiderTxn,
    Issuer,
    Notice144,
    ParseError,
    Politician,
    PriceBar,
    PriceSeries,
    Quarter13F,
    SecIndexEntry,
    Security,
    Stake13DG,
)
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import CANCELLING, RUNNING, SUCCEEDED
from carney.queries import congress
from carney.sources.sec.form13f.model import FORMS_13F
from carney.sources.sec.form144.matching import match_status, matched_shares
from carney.sources.sec.form144.model import FORMS_144
from carney.sources.sec.ownership.model import OWNERSHIP_FORMS
from carney.sources.sec.schedule13.model import FORMS_13DG


@dataclass(frozen=True)
class SourceInfo:
    """An ingestion source as the status page shows it."""

    #: ``ingest_run.source``, ``parse_error.source`` and ``source_state.source``.
    name: str
    label: str
    #: ``filing.source`` and form types of the filings it produces.
    filing_source: str
    forms: tuple[str, ...]


INSIDER = SourceInfo(
    name="sec-insider",
    label="Insider filings (Forms 3, 4, 5)",
    filing_source="sec",
    forms=tuple(sorted(OWNERSHIP_FORMS)),
)
FORM13F = SourceInfo(
    name="sec-13f",
    label="Institutional holdings (Form 13F)",
    filing_source="sec",
    forms=tuple(sorted(FORMS_13F)),
)
SCHEDULE13 = SourceInfo(
    name="sec-13dg",
    label="5% holders (Schedules 13D and 13G)",
    filing_source="sec",
    forms=tuple(sorted(FORMS_13DG)),
)
FORM144 = SourceInfo(
    name="sec-144",
    label="Proposed sales (Form 144)",
    filing_source="sec",
    forms=tuple(sorted(FORMS_144)),
)
HOUSE = SourceInfo(
    name="congress-house",
    label="House trade reports (PTRs)",
    filing_source="house",
    forms=("PTR",),
)
SENATE = SourceInfo(
    name="congress-senate",
    label="Senate trade reports (PTRs)",
    filing_source="senate",
    forms=("PTR",),
)
SOURCES: dict[str, SourceInfo] = {
    source.name: source for source in (INSIDER, FORM13F, SCHEDULE13, FORM144, HOUSE, SENATE)
}
#: Congress sources: their own work queue, documents and rows.
CONGRESS_SOURCES = frozenset({HOUSE.name, SENATE.name})
#: Daily prices: not a filing source, shown on its own (PX-1 to PX-4).
PRICES = SourceInfo(name="prices", label="Daily prices", filing_source="", forms=())
#: CUSIP -> ticker mapping for 13F holdings (ID-1 to ID-4).
CUSIPS = SourceInfo(name="cusips", label="CUSIP mapping", filing_source="", forms=())


@dataclass
class Freshness:
    source: SourceInfo
    latest_public_date: date | None
    last_success_at: datetime | None
    running: bool


@dataclass
class SourceStatus:
    source: SourceInfo
    latest_public_date: date | None
    last_success: IngestRun | None
    last_run: IngestRun | None
    running: list[IngestRun]
    #: Where coverage starts and how far each ingestion path has got.
    coverage: dict[str, date | None]
    counts: dict[str, int]
    #: Unresolved failures by stage (fetch, parse, load).
    errors: dict[str, int]
    #: Per-filing work queue entries by status.
    queue: dict[str, int]
    #: Rows failing a data-quality check, by flag (NF-R3).
    flags: dict[str, int] = field(default_factory=dict)


@dataclass
class PriceStatus:
    latest_date: date | None
    last_success: IngestRun | None
    last_run: IngestRun | None
    running: list[IngestRun]
    #: securities, listed, with_prices, no_data (PX-4), failing, mismatched (NF-R3)
    counts: dict[str, int]
    #: Series by the provider that supplied their latest bars (PX-3).
    providers: dict[str, int]
    #: Suspicious bars by flag (PX-3).
    flags: dict[str, int]
    #: Filings' open-market prices compared with the day's range, and how many were outside.
    trades_checked: int
    trades_off: int


@dataclass
class CusipStatus:
    last_success: IngestRun | None
    last_run: IngestRun | None
    running: list[IngestRun]
    #: CUSIPs by status: pending, mapped, unlisted, not_found, invalid
    counts: dict[str, int]
    #: Mapped by name, or to a ticker whose company could not be confirmed (ID-4 reviews these).
    low_confidence: int
    overrides: int
    #: The latest complete quarter's long value, and how much of it has a ticker and a priced
    #: security (SRS acceptance #3), as of the last mapping run.
    coverage: dict[str, Any] | None


@dataclass
class JobInfo:
    id: int
    task_name: str
    status: str
    queue: str
    args: dict[str, Any]
    attempts: int
    abort_requested: bool
    scheduled_at: datetime | None
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    run_id: int | None


@dataclass
class WorkerInfo:
    id: int
    last_heartbeat: datetime


def latest_public_date(session: Session, source: SourceInfo) -> date | None:
    return session.scalar(
        select(Filing.public_date)
        .where(Filing.source == source.filing_source, Filing.form_type.in_(source.forms))
        .order_by(Filing.public_date.desc())
        .limit(1)
    )


def _last_run(session: Session, source: str, *, succeeded: bool) -> IngestRun | None:
    stmt = select(IngestRun).where(IngestRun.source == source)
    if succeeded:
        stmt = stmt.where(IngestRun.status == SUCCEEDED).order_by(IngestRun.finished_at.desc())
    else:
        stmt = stmt.order_by(IngestRun.started_at.desc(), IngestRun.id.desc())
    return session.scalars(stmt.limit(1)).first()


def running_runs(session: Session, source: str | None = None) -> list[IngestRun]:
    stmt = select(IngestRun).where(IngestRun.status.in_([RUNNING, CANCELLING]))
    if source is not None:
        stmt = stmt.where(IngestRun.source == source)
    return list(session.scalars(stmt.order_by(IngestRun.started_at)))


def freshness(session: Session) -> list[Freshness]:
    """How fresh each source's data is (UI-10)."""
    found = []
    for source in SOURCES.values():
        success = _last_run(session, source.name, succeeded=True)
        found.append(
            Freshness(
                source=source,
                latest_public_date=latest_public_date(session, source),
                last_success_at=success.finished_at if success else None,
                running=bool(running_runs(session, source.name)),
            )
        )
    success = _last_run(session, PRICES.name, succeeded=True)
    found.append(
        Freshness(
            source=PRICES,
            latest_public_date=latest_price_date(session),
            last_success_at=success.finished_at if success else None,
            running=bool(running_runs(session, PRICES.name)),
        )
    )
    return found


def _counted(session: Session, stmt: Any) -> dict[str, int]:
    return dict(session.execute(stmt).all())


def _flag_counts(session: Session, table: Any, column: Any) -> dict[str, int]:
    """Rows by data-quality flag, for a table with a ``flags`` array (NF-R3)."""
    flag = func.unnest(column).table_valued("flag").alias("flag")
    return _counted(
        session,
        select(flag.c.flag, func.count())
        .select_from(table)
        .join(flag, text("true"))
        .where(func.cardinality(column) > 0)
        .group_by(flag.c.flag)
        .order_by(flag.c.flag),
    )


def stake_counts(session: Session) -> dict[str, int]:
    """13D and 13G filings by how they were read (XML or text) and how sure the numbers are
    (SRS acceptance #1), with the holders, companies and chains they cover."""
    s = Stake13DG
    row = session.execute(
        select(
            func.count().filter(s.schedule == "13D"),
            func.count().filter(s.schedule == "13G"),
            func.count().filter(s.method == "xml"),
            func.count().filter(s.method == "text"),
            func.count().filter(s.confidence == "high"),
            func.count().filter(s.confidence == "low"),
            func.count().filter(s.confidence == "none"),
            func.count(func.distinct(s.filer_id)),
            func.count(func.distinct(s.issuer_id)),
            func.count(func.distinct(s.chain_key)),
        )
    ).one()
    keys = (
        "schedule_13d",
        "schedule_13g",
        "read_from_xml",
        "read_from_text",
        "high_confidence",
        "low_confidence",
        "no_numbers",
        "holders",
        "companies",
        "chains",
    )
    return dict(zip(keys, row, strict=True))


def notice_counts(session: Session) -> dict[str, int]:
    """Current Form 144 notices by whether Form 4 sales followed them (144-2)."""
    status = match_status(matched_shares(), func.current_date()).label("status")
    rows = dict(
        session.execute(
            select(status, func.count())
            .select_from(Notice144)
            .join(Filing, Filing.id == Notice144.filing_id)
            .where(Filing.superseded_by_id.is_(None))
            .group_by(status)
        ).all()
    )
    sellers = session.scalar(select(func.count(func.distinct(Notice144.seller_filer_id)))) or 0
    return {
        "sale_reported": rows.get("matched", 0),
        "partly_reported": rows.get("partial", 0),
        "no_sale_yet": rows.get("open", 0),
        "no_sale_in_window": rows.get("expired", 0),
        "sellers": sellers,
    }


def _state_date(value: dict[str, Any] | None, key: str) -> date | None:
    text_value = (value or {}).get(key)
    return date.fromisoformat(text_value) if text_value else None


def source_status(session: Session, source: SourceInfo, *, start_date: date) -> SourceStatus:
    """Everything the status page shows for one source (ING-10)."""
    counts = {
        "filings": session.scalar(
            select(func.count())
            .select_from(Filing)
            .where(Filing.source == source.filing_source, Filing.form_type.in_(source.forms))
        )
        or 0,
    }
    flags: dict[str, int] = {}
    if source is INSIDER:
        txn_counts = session.execute(
            select(
                func.count().filter(InsiderTxn.is_holding.is_(False)),
                func.count().filter(InsiderTxn.is_holding),
            )
        ).one()
        counts["transactions"], counts["holdings"] = txn_counts
        # Other sources share these tables (13F managers, companies held by funds): count only
        # those with insider filings.
        counts["issuers"] = (
            session.scalar(
                select(func.count())
                .select_from(Issuer)
                .where(
                    exists().where(
                        Filing.issuer_id == Issuer.id,
                        Filing.form_type.in_(sorted(OWNERSHIP_FORMS)),
                    )
                )
            )
            or 0
        )
        counts["insiders"] = (
            session.scalar(
                select(func.count())
                .select_from(Filer)
                .where(exists().where(FilingOwner.filer_id == Filer.id))
            )
            or 0
        )
        flags = _flag_counts(session, InsiderTxn, InsiderTxn.flags)
    elif source is FORM13F:
        managers, holdings, quarters = session.execute(
            select(
                func.count(func.distinct(Filing13F.manager_id)),
                func.coalesce(func.sum(Filing13F.row_count), 0),
                func.count(func.distinct(Filing13F.quarter)),
            )
        ).one()
        counts.update(managers=managers, holdings=int(holdings), quarters=quarters)
        counts["quarters_to_rebuild"] = (
            session.scalar(
                select(func.count())
                .select_from(Quarter13F)
                .where(
                    Quarter13F.dirty_at.is_not(None),
                    Quarter13F.rebuilt_at.is_(None) | (Quarter13F.dirty_at > Quarter13F.rebuilt_at),
                )
            )
            or 0
        )
        # Per filing: totals, amendments, units.
        flags = _flag_counts(session, Filing13F, Filing13F.flags)
    elif source is SCHEDULE13:
        counts.update(stake_counts(session))
    elif source is FORM144:
        counts.update(notice_counts(session))
    elif source.name in CONGRESS_SOURCES:
        counts.update(congress_counts(session, source))
        flags = _congress_flags(session, source)
    return SourceStatus(
        source=source,
        latest_public_date=latest_public_date(session, source),
        last_success=_last_run(session, source.name, succeeded=True),
        last_run=_last_run(session, source.name, succeeded=False),
        running=running_runs(session, source.name),
        coverage={
            "start_date": start_date,
            "datasets_through": _state_date(get_state(session, source.name, "datasets"), "through"),
            "per_filing_from": _state_date(get_state(session, source.name, "coverage"), "from"),
        },
        counts=counts,
        errors=_counted(
            session,
            select(ParseError.stage, func.count())
            .where(ParseError.source == source.name, ParseError.resolved_at.is_(None))
            .group_by(ParseError.stage),
        ),
        queue=_counted(
            session,
            select(CongressIndexEntry.status, func.count())
            .where(CongressIndexEntry.source == source.filing_source)
            .group_by(CongressIndexEntry.status),
        )
        if source.name in CONGRESS_SOURCES
        else _counted(
            session,
            select(SecIndexEntry.status, func.count())
            .where(SecIndexEntry.form_type.in_(source.forms))
            .group_by(SecIndexEntry.status),
        ),
        flags=flags,
    )


def congress_notice(session: Session, source: SourceInfo, *, enabled: bool) -> str | None:
    """Why a Congress source isn't loading: off in settings, or refused by its site (NF-C2)."""
    chamber = source.filing_source
    if not enabled:
        return f"Off in settings (congress.{chamber}): scheduled runs skip it."
    access = get_state(session, source.name, "access")
    if access and not access.get("ok", True):
        checked = (access.get("checked_at") or "")[:10]
        return (
            f"Off since {checked}: {access.get('reason')}. carney doesn't work around a refusal; "
            "the next daily run asks once more."
        )
    return None


def congress_counts(session: Session, source: SourceInfo) -> dict[str, int]:
    """Documents by how they were read, rows, late rows, members and unmatched filers, and the
    share of electronic reports parsed (acceptance #1), in thousandths."""
    by_doc = (
        select(CongressDocument)
        .join(Filing, Filing.id == CongressDocument.filing_id)
        .where(Filing.source == source.filing_source)
        .subquery()
    )
    parsed, unparsed, failed, electronic, electronic_parsed = session.execute(
        select(
            func.count().filter(by_doc.c.parse_status == "parsed"),
            func.count().filter(by_doc.c.parse_status == "unparsed"),
            func.count().filter(by_doc.c.parse_status == "failed"),
            func.count().filter(by_doc.c.kind == "electronic"),
            func.count().filter(by_doc.c.kind == "electronic", by_doc.c.parse_status == "parsed"),
        )
    ).one()
    rows, late, manual = session.execute(
        select(
            func.count(),
            func.count().filter(CongressTxn.late),
            func.count().filter(CongressTxn.method == "manual"),
        )
        .join(Filing, Filing.id == CongressTxn.filing_id)
        .where(Filing.source == source.filing_source)
    ).one()
    filers = select(by_doc.c.politician_id).distinct().scalar_subquery()
    members, unmatched = session.execute(
        select(
            func.count().filter(Politician.bioguide_id.is_not(None)),
            func.count().filter(Politician.bioguide_id.is_(None)),
        ).where(Politician.id.in_(filers))
    ).one()
    return {
        "parsed": parsed,
        "unparsed": unparsed,
        "failed": failed,
        "transactions": rows,
        "late": late,
        "manual_rows": manual,
        "members": members,
        "unmatched_filers": unmatched,
        "assets_to_review": congress.assets_to_review(session),
        "documents_to_enter": congress.open_documents(session, source.filing_source),
        "electronic_parsed_permille": round(1000 * electronic_parsed / electronic)
        if electronic
        else 0,
    }


def _congress_flags(session: Session, source: SourceInfo) -> dict[str, int]:
    flag = func.unnest(CongressTxn.flags).table_valued("flag").alias("flag")
    return _counted(
        session,
        select(flag.c.flag, func.count())
        .select_from(CongressTxn)
        .join(Filing, Filing.id == CongressTxn.filing_id)
        .join(flag, text("true"))
        .where(Filing.source == source.filing_source, func.cardinality(CongressTxn.flags) > 0)
        .group_by(flag.c.flag)
        .order_by(flag.c.flag),
    )


def latest_price_date(session: Session) -> date | None:
    """The latest day with prices (UI-10)."""
    return session.scalar(select(func.max(PriceSeries.last_date)).where(PriceSeries.status == "ok"))


def price_status(session: Session) -> PriceStatus:
    """The prices section of the status page."""
    securities = session.execute(
        select(func.count(), func.count().filter(Security.listed)).select_from(Security)
    ).one()
    series = session.execute(
        select(
            func.count().filter(PriceSeries.status == "ok"),
            func.count().filter(PriceSeries.status == "no_data"),
            func.count().filter(PriceSeries.failures > 0),
            func.count().filter(PriceSeries.mismatch),
            func.coalesce(func.sum(PriceSeries.trades_checked), 0),
            func.coalesce(func.sum(PriceSeries.trades_off), 0),
        )
    ).one()
    return PriceStatus(
        latest_date=latest_price_date(session),
        last_success=_last_run(session, PRICES.name, succeeded=True),
        last_run=_last_run(session, PRICES.name, succeeded=False),
        running=running_runs(session, PRICES.name),
        counts={
            "securities": securities[0],
            "listed": securities[1],
            "with_prices": series[0],
            "no_data": series[1],
            "failing": series[2],
            "mismatched": series[3],
        },
        providers=_counted(
            session,
            select(PriceSeries.provider, func.count())
            .where(PriceSeries.provider.is_not(None))
            .group_by(PriceSeries.provider)
            .order_by(PriceSeries.provider),
        ),
        flags=_flag_counts(session, PriceBar, PriceBar.flags),
        trades_checked=int(series[4]),
        trades_off=int(series[5]),
    )


def cusip_status(session: Session) -> CusipStatus:
    """The CUSIP mapping section of the status page."""
    return CusipStatus(
        last_success=_last_run(session, CUSIPS.name, succeeded=True),
        last_run=_last_run(session, CUSIPS.name, succeeded=False),
        running=running_runs(session, CUSIPS.name),
        counts=_counted(
            session,
            select(CusipMap.status, func.count())
            .group_by(CusipMap.status)
            .order_by(CusipMap.status),
        ),
        low_confidence=session.scalar(
            select(func.count()).select_from(CusipMap).where(CusipMap.confidence == "low")
        )
        or 0,
        overrides=session.scalar(select(func.count()).select_from(CusipOverride)) or 0,
        coverage=get_state(session, CUSIPS.name, "coverage"),
    )


def list_runs(
    session: Session,
    *,
    source: str | None = None,
    status: str | None = None,
    before_id: int | None = None,
    limit: int = 50,
) -> list[IngestRun]:
    stmt = select(IngestRun)
    if source is not None:
        stmt = stmt.where(IngestRun.source == source)
    if status is not None:
        stmt = stmt.where(IngestRun.status == status)
    if before_id is not None:
        stmt = stmt.where(IngestRun.id < before_id)
    return list(session.scalars(stmt.order_by(IngestRun.id.desc()).limit(limit)))


def list_errors(
    session: Session,
    *,
    source: str | None = None,
    stage: str | None = None,
    resolved: bool = False,
    before_id: int | None = None,
    limit: int = 50,
) -> list[ParseError]:
    stmt = select(ParseError)
    if source is not None:
        stmt = stmt.where(ParseError.source == source)
    if stage is not None:
        stmt = stmt.where(ParseError.stage == stage)
    stmt = stmt.where(
        ParseError.resolved_at.is_not(None) if resolved else ParseError.resolved_at.is_(None)
    )
    if before_id is not None:
        stmt = stmt.where(ParseError.id < before_id)
    return list(session.scalars(stmt.order_by(ParseError.id.desc()).limit(limit)))


_JOBS_SQL = text(
    """
    SELECT j.id, j.task_name, j.status::text AS status, j.queue_name AS queue, j.args,
           j.attempts, j.abort_requested, j.scheduled_at,
           (SELECT min(e.at) FROM procrastinate_events e
             WHERE e.job_id = j.id AND e.type = 'deferred') AS queued_at,
           (SELECT max(e.at) FROM procrastinate_events e
             WHERE e.job_id = j.id AND e.type = 'started') AS started_at,
           (SELECT max(e.at) FROM procrastinate_events e
             WHERE e.job_id = j.id
               AND e.type IN ('succeeded', 'failed', 'cancelled', 'aborted')) AS finished_at,
           (SELECT max(r.id) FROM ingest_run r WHERE r.job_id = j.id) AS run_id
    FROM procrastinate_jobs j
    WHERE (:active = false OR j.status IN ('todo', 'doing'))
    ORDER BY j.id DESC
    LIMIT :limit
    """
)


def list_jobs(session: Session, *, active: bool = False, limit: int = 30) -> list[JobInfo]:
    """Jobs in the queue, newest first: all recent ones, or only queued and running ones."""
    rows = session.execute(_JOBS_SQL, {"active": active, "limit": limit}).mappings().all()
    return [JobInfo(**row) for row in rows]


def workers(session: Session) -> list[WorkerInfo]:
    rows = session.execute(
        text("SELECT id, last_heartbeat FROM procrastinate_workers ORDER BY last_heartbeat DESC")
    ).all()
    return [WorkerInfo(worker_id, heartbeat) for worker_id, heartbeat in rows]


def cancel_job(session: Session, job_id: int) -> bool:
    """Cancel a queued job, or ask a running one to stop at its next heartbeat. The caller
    commits. False when the job is not queued or running."""
    cancelled = session.scalar(
        text("SELECT procrastinate_cancel_job_v1(:job_id, true, false)"), {"job_id": job_id}
    )
    return cancelled is not None
