"""CUSIP -> ticker and company for 13F holdings (ID-1 to ID-3).

One mapping run:

1. Collects the CUSIPs of quarters whose filings changed into ``cusip_map``, with the most
   common name and class filers gave them and their value and holders in their latest quarter,
   and the name and class SEC's latest 13(f) list gives them (checked for a new list weekly).
2. Applies the operator's overrides (ID-4): they win over every other source.
3. Asks OpenFIGI about pending CUSIPs, most valuable first, until a time limit (SRS Q-3); the
   next run continues. The US listing's ticker is kept, and its company is taken from SEC's
   ticker list when the names agree, or from the tickers seen in Form 3/4/5 filings (a ticker
   can be reused by another company: ID-2).
4. Matches what OpenFIGI doesn't know by name against SEC's ticker list and the companies in the
   database, at low confidence.
5. Creates companies for CIKs not yet in the database (so the nightly price job prices them),
   links each mapping to its priced security, and marks the quarters whose mappings changed for
   rebuilding (NF-R2).
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import Engine, case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from carney.archive import RawArchive
from carney.db.models import (
    CusipMap,
    CusipOverride,
    Issuer,
    IssuerTicker,
    Quarter13F,
    RawDocument,
)
from carney.db.models.identifiers import INVALID, MAPPED, NOT_FOUND, PENDING, UNLISTED
from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.net.openfigi import URL as OPENFIGI_URL
from carney.net.openfigi import FigiAnswer, OpenFigiClient
from carney.net.sec import SecHttpError
from carney.sources.identifiers import cusip as cusips
from carney.sources.identifiers.figi import Listing, pick_listing
from carney.sources.identifiers.list13f import (
    LIST_PAGE,
    ListedSecurity,
    latest_list,
    parse_list,
)
from carney.sources.identifiers.names import any_agree, name_key
from carney.sources.identifiers.sic import fill_sic
from carney.sources.prices.tickers import (
    COMPANY_TICKERS_URL,
    ListedTicker,
    clean_ticker,
    parse_company_tickers,
    sec_symbol,
)
from carney.sources.sec.context import SecContext
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.form13f.loader import mark_dirty

logger = logging.getLogger(__name__)

SOURCE = "cusips"
OPENFIGI, NAME, MANUAL = "openfigi", "name", "manual"
HIGH, LOW = "high", "low"
#: Session-level advisory lock: one mapping run at a time.
LOCK_KEY = 13014
_UPSERT_BATCH = 5000
#: A company with more tickers than this (a fund trust with many series) is never matched by
#: name alone: the name can't say which one.
_MAX_NAME_TICKERS = 3
_CLASS = re.compile(r"\bCL(?:ASS)?\s*-?\s*([A-Z])\b")


# --- collecting ---------------------------------------------------------------------------------

_COLLECT = text(
    """
    SELECT h.cusip,
           mode() WITHIN GROUP (ORDER BY h.name) AS name,
           mode() WITHIN GROUP (ORDER BY h.title_of_class) AS title_of_class,
           coalesce(sum(h.value * f.value_unit * f.unit_fix)
                    FILTER (WHERE h.put_call IS NULL), 0)::bigint AS value,
           count(DISTINCT f.manager_id) AS holders
    FROM holding_13f AS h
    JOIN filing_13f AS f ON f.filing_id = h.filing_id
    JOIN filing AS g ON g.id = h.filing_id
    WHERE h.quarter = :quarter AND h.cusip IS NOT NULL AND g.superseded_by_id IS NULL
    GROUP BY h.cusip
    """
)


def collect(session: Session, run: Run | None = None) -> int:
    """Collect the CUSIPs of quarters loaded since they were last collected; returns how many
    quarters were. Commits per quarter."""
    quarters = list(
        session.scalars(
            select(Quarter13F.quarter)
            .where(
                Quarter13F.loaded_at.is_not(None),
                (Quarter13F.cusips_at.is_(None)) | (Quarter13F.loaded_at > Quarter13F.cusips_at),
            )
            .order_by(Quarter13F.quarter)
        )
    )
    for quarter in quarters:
        started = func.now()
        rows = session.execute(_COLLECT, {"quarter": quarter}).all()
        values = [
            {
                "cusip": row.cusip,
                "status": PENDING if cusips.is_valid(row.cusip) else INVALID,
                "name": row.name,
                "title_of_class": row.title_of_class,
                "first_quarter": quarter,
                "last_quarter": quarter,
                "value": row.value,
                "holders": row.holders,
            }
            for row in rows
        ]
        for start in range(0, len(values), _UPSERT_BATCH):
            stmt = pg_insert(CusipMap).values(values[start : start + _UPSERT_BATCH])
            latest = stmt.excluded.last_quarter >= CusipMap.last_quarter
            session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[CusipMap.cusip],
                    set_={
                        "first_quarter": func.least(
                            CusipMap.first_quarter, stmt.excluded.first_quarter
                        ),
                        "last_quarter": func.greatest(
                            CusipMap.last_quarter, stmt.excluded.last_quarter
                        ),
                        **{
                            column: func.coalesce(
                                _when(latest, getattr(stmt.excluded, column)),
                                getattr(CusipMap, column),
                            )
                            for column in ("name", "title_of_class", "value", "holders")
                        },
                    },
                )
            )
        session.execute(
            update(Quarter13F).where(Quarter13F.quarter == quarter).values(cusips_at=started)
        )
        session.commit()
        if run is not None:
            run.add(cusip_quarters_collected=1, cusips_collected=len(values))
            run.heartbeat()
    return len(quarters)


def _when(condition, value):
    return case((condition, value), else_=None)


# --- SEC's 13(f) list ----------------------------------------------------------------------------

#: How often the list's page is checked for a new quarter's list.
LIST_CHECK_DAYS = 7

_APPLY_LIST = text(
    """
    UPDATE cusip_map AS m SET list_name = v.name, list_class = v.cls, updated_at = now()
    FROM unnest(CAST(:cusips AS text[]), CAST(:names AS text[]), CAST(:classes AS text[]))
        AS v(cusip, name, cls)
    WHERE m.cusip = v.cusip
      AND (m.list_name IS DISTINCT FROM v.name OR m.list_class IS DISTINCT FROM v.cls)
    """
)


def official_list(ctx: SecContext, run: Run) -> list[ListedSecurity]:
    """SEC's latest 13(f) list: downloaded when a new one is out (the page is checked weekly),
    else read from the archive. Empty when it was never fetched and SEC can't be reached."""
    today = ctx.today()
    with ctx.sessions() as session:
        state = get_state(session, SOURCE, "list") or {}
    checked = state.get("checked")
    if checked is None or (today - date.fromisoformat(checked)).days >= LIST_CHECK_DAYS:
        try:
            page = ctx.client.get(LIST_PAGE)
            ref = latest_list(page.content.decode("utf-8", "replace")) if page else None
            if ref is not None and ref.label != state.get("label"):
                fetched = ctx.client.get(ref.url)
                if fetched is not None:
                    with ctx.sessions() as session:
                        doc = ctx.archive.put(
                            session,
                            source="sec",
                            url=fetched.url,
                            content=fetched.content,
                            content_type=fetched.content_type,
                        )
                        session.commit()
                    state = {"label": ref.label, "raw_document_id": doc.id}
                    run.add(list_downloaded=1)
            state["checked"] = today.isoformat()
            with ctx.sessions() as session:
                put_state(session, SOURCE, "list", state)
                session.commit()
        except (SecHttpError, httpx.HTTPError) as exc:
            logger.warning("could not check SEC's 13(f) list: %s", exc)
            run.add(list_failed=1)
    doc_id = state.get("raw_document_id")
    if doc_id is None:
        return []
    with ctx.sessions() as session:
        doc = session.get(RawDocument, doc_id)
        return parse_list(ctx.archive.read(doc)) if doc is not None else []


def apply_list(session: Session, listed: Sequence[ListedSecurity]) -> int:
    """Record the list's name and class on the CUSIPs it lists; returns rows changed."""
    if not listed:
        return 0
    return session.execute(
        _APPLY_LIST,
        {
            "cusips": [s.cusip for s in listed],
            "names": [s.name for s in listed],
            "classes": [s.title_of_class for s in listed],
        },
    ).rowcount


# --- who uses which ticker ----------------------------------------------------------------------


@dataclass
class Directory:
    """Companies and their tickers: SEC's current list, and the companies in the database with
    the tickers their filings used."""

    listing: list[ListedTicker]
    today: date
    by_ticker: dict[str, ListedTicker] = field(default_factory=dict)
    by_cik: dict[str, list[ListedTicker]] = field(default_factory=lambda: defaultdict(list))
    listed_by_key: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: issuer.cik -> (id, name, latest ticker)
    issuers: dict[str, tuple[int, str, str | None]] = field(default_factory=dict)
    issuers_by_key: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: ticker -> CIKs of companies whose filings or listing used it
    history: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def __post_init__(self) -> None:
        for row in self.listing:
            self.by_ticker.setdefault(row.ticker, row)
            self.by_cik[row.cik].append(row)
            self.listed_by_key[name_key(row.name)].add(row.cik)

    @classmethod
    def load(cls, session: Session, listing: list[ListedTicker], today: date) -> Directory:
        found = cls(listing=listing, today=today)
        by_id: dict[int, str] = {}
        for issuer_id, cik, name, ticker in session.execute(
            select(Issuer.id, Issuer.cik, Issuer.name, Issuer.ticker)
        ):
            found.issuers[cik] = (issuer_id, name, ticker)
            found.issuers_by_key[name_key(name)].add(cik)
            by_id[issuer_id] = cik
        for issuer_id, ticker in session.execute(
            select(IssuerTicker.issuer_id, IssuerTicker.ticker)
        ):
            found.history[sec_symbol(ticker)].add(by_id[issuer_id])
        return found

    def name_of(self, cik: str) -> str | None:
        if cik in self.issuers:
            return self.issuers[cik][1]
        listed = self.by_cik.get(cik)
        return listed[0].name if listed else None

    def issuer_id(self, session: Session, cik: str, name: str | None) -> int:
        """The company's id, creating it when it is new (named as SEC's list names it)."""
        if cik in self.issuers:
            return self.issuers[cik][0]
        name = self.name_of(cik) or name or cik
        issuer_id = session.scalar(
            pg_insert(Issuer)
            .values(cik=cik, name=name, name_as_of=self.today)
            .on_conflict_do_update(index_elements=[Issuer.cik], set_={"cik": Issuer.cik})
            .returning(Issuer.id)
        )
        if issuer_id is None:
            raise RuntimeError(f"could not create issuer {cik}")
        self.issuers[cik] = (issuer_id, name, None)
        return issuer_id


def archived_listing(session: Session, archive: RawArchive) -> list[ListedTicker]:
    """SEC's ticker list as last fetched (by this job or the price job), without fetching."""
    doc = session.scalars(
        select(RawDocument)
        .where(RawDocument.url == COMPANY_TICKERS_URL)
        .order_by(RawDocument.id.desc())
        .limit(1)
    ).first()
    return parse_company_tickers(archive.read(doc)) if doc is not None else []


def fetch_listing(ctx: SecContext, run: Run) -> list[ListedTicker]:
    """SEC's current tickers (archived), or the last archived copy when SEC can't be reached."""
    try:
        fetched = ctx.client.get(COMPANY_TICKERS_URL)
    except (SecHttpError, httpx.HTTPError) as exc:
        logger.warning("could not fetch SEC's ticker list: %s", exc)
        fetched = None
    with ctx.sessions() as session:
        if fetched is not None:
            ctx.archive.put(
                session,
                source="sec",
                url=fetched.url,
                content=fetched.content,
                content_type=fetched.content_type,
            )
            session.commit()
            return parse_company_tickers(fetched.content)
        run.add(listing_failed=1)
        return archived_listing(session, ctx.archive)


# --- deciding -------------------------------------------------------------------------------------


@dataclass
class Resolution:
    status: str
    source: str | None = None
    confidence: str | None = None
    ticker: str | None = None
    cik: str | None = None
    note: str | None = None
    listing: Listing | None = None


def resolve_answer(
    answer: FigiAnswer, names: Sequence[str | None], directory: Directory
) -> Resolution:
    """What OpenFIGI's answer for a CUSIP says, checked against who uses the ticker now."""
    if answer.error:
        status = INVALID if "invalid" in answer.error.lower() else NOT_FOUND
        return Resolution(status, OPENFIGI, note=f"OpenFIGI: {answer.error}")
    listing = pick_listing(answer.listings)
    if listing is None:
        return Resolution(NOT_FOUND, OPENFIGI, note=f"OpenFIGI: {answer.warning or 'no listings'}")
    if listing.ticker is None:
        note = (
            "delisted"
            if listing.delisted
            else f"no US equity listing ({listing.market_sector or 'unknown sector'})"
        )
        return Resolution(UNLISTED, OPENFIGI, HIGH, note=note, listing=listing)
    ticker = listing.ticker
    names = [*names, listing.name]
    owner = directory.by_ticker.get(ticker)
    if owner is not None and any_agree(owner.name, names):
        return Resolution(MAPPED, OPENFIGI, HIGH, ticker, owner.cik, listing=listing)
    earlier = [
        cik
        for cik in sorted(directory.history.get(ticker, ()))
        if any_agree(directory.name_of(cik), names)
    ]
    if len(earlier) == 1:
        note = (
            "ticker not in SEC's current list"
            if owner is None
            else f"ticker now used by {owner.name}"
        )
        return Resolution(MAPPED, OPENFIGI, HIGH, ticker, earlier[0], note, listing)
    if owner is not None:
        return Resolution(
            MAPPED,
            OPENFIGI,
            LOW,
            ticker,
            note=f"ticker now belongs to {owner.name}; the company could not be confirmed",
            listing=listing,
        )
    return Resolution(
        MAPPED,
        OPENFIGI,
        HIGH,
        ticker,
        note="ticker not in SEC's list of companies",
        listing=listing,
    )


def _class_ticker(tickers: list[ListedTicker], title_of_class: str | None) -> str | None:
    """The ticker of the class named in ``title_of_class`` ("CL B" -> XYZ-B), else the main
    class; None when the company has too many tickers to guess."""
    match = _CLASS.search((title_of_class or "").upper())
    if match:
        for row in tickers:
            if row.ticker.endswith(f"-{match.group(1)}"):
                return row.ticker
    if len(tickers) > _MAX_NAME_TICKERS:
        return None
    return next((row.ticker for row in tickers if row.primary), tickers[0].ticker)


def match_by_name(
    names: Sequence[str | None], title_of_class: str | None, directory: Directory
) -> Resolution | None:
    """A company whose name is the same, in SEC's ticker list or (no longer listed) in the
    database: low confidence (ID-1)."""
    for name in names:
        key = name_key(name)
        if not key:
            continue
        listed = directory.listed_by_key.get(key, set())
        if len(listed) == 1:
            (cik,) = listed
            ticker = _class_ticker(directory.by_cik[cik], title_of_class)
            if ticker is not None:
                return Resolution(
                    MAPPED, NAME, LOW, ticker, cik, f"matched by name to {directory.name_of(cik)}"
                )
        known = directory.issuers_by_key.get(key, set())
        if not listed and len(known) == 1:
            (cik,) = known
            ticker = clean_ticker(directory.issuers[cik][2])
            if ticker is not None:
                return Resolution(
                    MAPPED,
                    NAME,
                    LOW,
                    ticker,
                    cik,
                    f"matched by name to {directory.name_of(cik)}, no longer listed",
                )
    return None


# --- writing ------------------------------------------------------------------------------------


def _write(
    session: Session,
    cusip: str,
    resolution: Resolution,
    directory: Directory,
    *,
    name: str | None,
    looked_up: bool,
) -> bool:
    """Store a resolution; True when the mapping (status, ticker or company) changed."""
    row = session.get(CusipMap, cusip)
    if row is None:
        row = CusipMap(cusip=cusip, status=PENDING, attempts=0)
        session.add(row)
    issuer_id = (
        directory.issuer_id(session, resolution.cik, name) if resolution.cik is not None else None
    )
    before = (row.status, row.ticker, row.issuer_id)
    row.status = resolution.status
    row.source = resolution.source
    row.confidence = resolution.confidence
    row.ticker = resolution.ticker
    row.issuer_id = issuer_id
    row.note = resolution.note
    listing = resolution.listing
    if listing is not None or resolution.source == OPENFIGI:
        row.exchange = listing.exchange if listing else None
        row.figi = listing.figi if listing else None
        row.composite_figi = listing.composite_figi if listing else None
        row.share_class_figi = listing.share_class_figi if listing else None
        row.security_type = listing.security_type if listing else None
        row.market_sector = listing.market_sector if listing else None
        row.figi_name = listing.name if listing else None
    now = datetime.now(EASTERN)
    if looked_up:
        row.attempts = (row.attempts or 0) + 1
        row.attempted_at = now
    if resolution.status in (MAPPED, UNLISTED):
        row.resolved_at = now
    return before != (row.status, row.ticker, row.issuer_id)


def apply_overrides(
    session: Session, directory: Directory, cusips: Iterable[str] | None = None
) -> set[str]:
    """Write overrides (every one, or those of ``cusips``) into ``cusip_map`` (ID-4); returns
    the CUSIPs that changed."""
    changed = set()
    stmt = select(CusipOverride)
    if cusips is not None:
        stmt = stmt.where(CusipOverride.cusip.in_(list(cusips)))
    for override in session.scalars(stmt):
        if override.no_security:
            resolution = Resolution(
                UNLISTED, MANUAL, HIGH, note=override.note or "no listed security (override)"
            )
        else:
            ticker = sec_symbol(override.ticker) if override.ticker else None
            cik = override.issuer_cik
            if cik is None and ticker is not None:
                if ticker in directory.by_ticker:
                    cik = directory.by_ticker[ticker].cik
                elif len(directory.history.get(ticker, ())) == 1:
                    (cik,) = directory.history[ticker]
            resolution = Resolution(MAPPED, MANUAL, HIGH, ticker, cik, override.note or "override")
        current = session.get(CusipMap, override.cusip)
        if (
            current is not None
            and current.source == MANUAL
            and (current.status, current.ticker, current.note)
            == (
                resolution.status,
                resolution.ticker,
                resolution.note,
            )
            and (resolution.cik is None or current.issuer_id is not None)
        ):
            continue
        if _write(
            session,
            override.cusip,
            resolution,
            directory,
            name=current.name if current else None,
            looked_up=False,
        ):
            changed.add(override.cusip)
    return changed


def release(session: Session, cusip: str) -> bool:
    """Forget a mapping so the next run looks the CUSIP up again (an override was removed).
    Returns True when there was a mapping to forget."""
    row = session.get(CusipMap, cusip)
    if row is None:
        return False
    for column in (
        "ticker",
        "exchange",
        "figi",
        "composite_figi",
        "share_class_figi",
        "security_type",
        "market_sector",
        "figi_name",
        "issuer_id",
        "security_id",
        "source",
        "confidence",
        "note",
        "resolved_at",
    ):
        setattr(row, column, None)
    row.status = PENDING if cusips.is_valid(cusip) else INVALID
    return True


def _pending(
    session: Session,
    limit: int,
    *,
    cusips: Sequence[str] | None,
    retry_not_found: bool,
    skip: set[str],
) -> list[CusipMap]:
    overridden = select(CusipOverride.cusip)
    stmt = select(CusipMap).where(CusipMap.cusip.not_in(overridden))
    if cusips is not None:
        stmt = stmt.where(CusipMap.cusip.in_(list(cusips)), CusipMap.status != INVALID)
    else:
        statuses = [PENDING, NOT_FOUND] if retry_not_found else [PENDING]
        stmt = stmt.where(CusipMap.status.in_(statuses))
    if skip:
        stmt = stmt.where(CusipMap.cusip.not_in(sorted(skip)))
    stmt = stmt.order_by(
        CusipMap.last_quarter.desc().nulls_last(), CusipMap.value.desc().nulls_last()
    )
    return list(session.scalars(stmt.limit(limit)))


_LINK = text(
    """
    WITH wanted AS (
        SELECT m.cusip,
               CASE WHEN m.status = 'mapped' AND m.issuer_id IS NOT NULL THEN
                   (SELECT s.id FROM security AS s
                    WHERE s.ticker = m.ticker AND s.issuer_id = m.issuer_id)
               END AS security_id
        FROM cusip_map AS m
        WHERE m.status = 'mapped' OR m.security_id IS NOT NULL
    )
    UPDATE cusip_map AS m SET security_id = w.security_id, updated_at = now()
    FROM wanted AS w
    WHERE m.cusip = w.cusip AND m.security_id IS DISTINCT FROM w.security_id
    RETURNING m.cusip
    """
)


def link_securities(session: Session) -> set[str]:
    """Point each mapping at its priced security: same ticker and same company. Clears links
    that no longer check out; returns the CUSIPs whose link changed."""
    return set(session.scalars(_LINK))


_QUARTERS_OF = text(
    """
    SELECT DISTINCT q.quarter
    FROM quarter_13f AS q
    JOIN cusip_map AS m ON q.quarter BETWEEN m.first_quarter AND m.last_quarter
    WHERE m.cusip = ANY(:cusips)
    """
)


def mark_cusips_dirty(session: Session, changed: Iterable[str]) -> int:
    """Mark the quarters holding these CUSIPs (and the quarters after) for rebuilding."""
    changed = sorted(set(changed))
    if not changed:
        return 0
    quarters = list(session.scalars(_QUARTERS_OF, {"cusips": changed}))
    mark_dirty(session, quarters, loaded=False)
    return len(quarters)


def relink(session: Session) -> int:
    """After securities changed (the price job): relink, and mark what changed dirty."""
    changed = link_securities(session)
    mark_cusips_dirty(session, changed)
    return len(changed)


# --- coverage -----------------------------------------------------------------------------------

#: 13F reports are due 45 days after the quarter; a few days more for the stragglers.
COMPLETE_AFTER_DAYS = 50

_COVERAGE = text(
    """
    SELECT coalesce(sum(d.dollars), 0)::bigint AS value,
           coalesce(sum(d.dollars) FILTER (WHERE m.status = 'mapped'), 0)::bigint AS mapped,
           coalesce(sum(d.dollars) FILTER (WHERE m.security_id IS NOT NULL), 0)::bigint AS linked
    FROM (
        SELECT h.cusip, h.value * f.value_unit * f.unit_fix AS dollars
        FROM holding_13f AS h
        JOIN filing_13f AS f ON f.filing_id = h.filing_id
        JOIN filing AS g ON g.id = h.filing_id
        WHERE h.quarter = :quarter AND h.put_call IS NULL AND g.superseded_by_id IS NULL
    ) AS d
    LEFT JOIN cusip_map AS m ON m.cusip = d.cusip
    """
)


_COMPLETE_QUARTER = text(
    """
    WITH counts AS (
        SELECT quarter, count(*) AS reports
        FROM filing_13f
        WHERE row_count > 0 AND quarter <= :bound
        GROUP BY quarter
    )
    SELECT max(quarter) FROM counts
    WHERE reports >= 0.25 * (SELECT max(reports) FROM counts)
    """
)


def latest_complete_quarter(session: Session, today: date) -> date | None:
    """The latest quarter whose filing deadline has passed and that has holdings reports in
    numbers (not just a few filed early or by mistake)."""
    bound = today - timedelta(days=COMPLETE_AFTER_DAYS)
    return session.scalar(_COMPLETE_QUARTER, {"bound": bound})


def record_coverage(session: Session, today: date) -> dict | None:
    """How much of the latest complete quarter's long value has a ticker (SRS acceptance #3),
    and a priced security; kept in ``source_state`` for the status page."""
    quarter = latest_complete_quarter(session, today)
    if quarter is None:
        return None
    row = session.execute(_COVERAGE, {"quarter": quarter}).one()
    found = {
        "quarter": quarter.isoformat(),
        "value": row.value,
        "mapped": row.mapped,
        "linked": row.linked,
        "at": datetime.now(EASTERN).isoformat(timespec="seconds"),
    }
    put_state(session, SOURCE, "coverage", found)
    return found


# --- the run ------------------------------------------------------------------------------------


def _try_lock(engine: Engine):
    conn = engine.connect()
    if conn.scalar(select(func.pg_try_advisory_lock(LOCK_KEY))):
        return conn
    conn.close()
    return None


def map_cusips(
    ctx: SecContext,
    run: Run,
    figi: OpenFigiClient,
    *,
    cusips: Sequence[str] | None = None,
    retry_not_found: bool = False,
    minutes: float | None = None,
    clock=time.monotonic,
) -> None:
    """One mapping run (see the module docstring). ``cusips``: only these (looked up again
    whatever their status, overrides aside); ``retry_not_found``: ask OpenFIGI again about
    CUSIPs it didn't know."""
    lock = _try_lock(ctx.engine)
    if lock is None:
        run.note(skipped="another CUSIP mapping run is in progress")
        return
    try:
        _map(
            ctx,
            run,
            figi,
            cusips=cusips,
            retry_not_found=retry_not_found,
            minutes=minutes,
            clock=clock,
        )
    finally:
        lock.execute(select(func.pg_advisory_unlock(LOCK_KEY)))
        lock.close()


def _map(
    ctx: SecContext,
    run: Run,
    figi: OpenFigiClient,
    *,
    cusips: Sequence[str] | None,
    retry_not_found: bool,
    minutes: float | None,
    clock,
) -> None:
    minutes = minutes if minutes is not None else ctx.settings.openfigi.max_minutes_per_run
    deadline = clock() + minutes * 60
    run.note(stage="collecting CUSIPs")
    with ctx.sessions() as session:
        collect(session, run)

    run.note(stage="SEC 13(f) list")
    listed = official_list(ctx, run)
    with ctx.sessions() as session:
        run.add(cusips_list_names=apply_list(session, listed))
        session.commit()

    run.note(stage="SEC ticker list")
    listing = fetch_listing(ctx, run)
    changed: set[str] = set()
    with ctx.sessions() as session:
        directory = Directory.load(session, listing, ctx.today())
        overridden = apply_overrides(session, directory)
        changed |= overridden
        session.commit()
    run.add(cusips_overridden=len(overridden))

    run.note(stage="OpenFIGI")
    done: set[str] = set()
    while clock() < deadline:
        run.heartbeat()
        with ctx.sessions() as session:
            batch = _pending(
                session,
                figi.batch_size,
                cusips=cusips,
                retry_not_found=retry_not_found,
                skip=done,
            )
            if not batch:
                break
            answers = figi.map_cusips([row.cusip for row in batch])
            ctx.archive.put(
                session,
                source="openfigi",
                url=OPENFIGI_URL,
                content=answers.content,
                content_type="application/json",
            )
            for row, answer in zip(batch, answers.answers, strict=True):
                resolution = resolve_answer(answer, [row.name, row.list_name], directory)
                if _write(session, row.cusip, resolution, directory, name=row.name, looked_up=True):
                    changed.add(row.cusip)
                run.add(**{f"cusips_{resolution.status}": 1})
                done.add(row.cusip)
            session.commit()
        run.add(figi_requests=1)
    else:
        run.note(stopped="time limit reached; the rest continues on the next run")

    run.note(stage="name matches")
    with ctx.sessions() as session:
        stmt = select(CusipMap).where(
            CusipMap.cusip.not_in(select(CusipOverride.cusip)),
            CusipMap.status.in_([NOT_FOUND, INVALID])
            | ((CusipMap.status == UNLISTED) & (CusipMap.note == "delisted")),
        )
        if cusips is not None:
            stmt = stmt.where(CusipMap.cusip.in_(list(cusips)))
        for row in session.scalars(stmt):
            found = match_by_name([row.list_name, row.name], row.title_of_class, directory)
            if found is None:
                continue
            if found.ticker == row.ticker and row.source == NAME:
                continue
            if _write(session, row.cusip, found, directory, name=row.name, looked_up=False):
                changed.add(row.cusip)
                run.add(cusips_name_matched=1)
        session.commit()

    run.note(stage="SIC codes")
    fill_sic(ctx, run)

    run.note(stage="linking securities")
    with ctx.sessions() as session:
        links = link_securities(session)
        run.add(cusip_links_changed=len(links))
        run.add(cusip_quarters_dirty=mark_cusips_dirty(session, changed | links))
        session.commit()
    with ctx.sessions() as session:
        coverage = record_coverage(session, ctx.today())
        session.commit()
    if coverage and coverage["value"]:
        run.note(
            coverage_quarter=coverage["quarter"],
            coverage_pct=round(100 * coverage["mapped"] / coverage["value"], 2),
        )
