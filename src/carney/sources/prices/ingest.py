"""Daily prices for every disclosed security and the benchmarks (PX-1 to PX-4).

One run:

1. Reads SEC's list of current tickers and records each known company's tickers (ID-2). Listed
   share classes of companies in the database, and the benchmarks, become securities. Companies no
   longer listed get a security from the ticker in their filings, unless a listed company now
   uses it.
2. Fetches what each due security is missing, trying the providers in the configured order (PX-2).
   Fallback providers are only asked about listed securities: free tiers are too small to spend on
   delisted ones. A security no provider has prices for is recorded as such (PX-4).
3. Checks the bars (PX-3) and compares filings' open-market prices with each day's trading range
   (NF-R3): a series that mostly disagrees probably belongs to another company.

Bars are fetched with a few days of overlap. If the overlap no longer matches what is stored (the
provider revised its data, or missed a split), the whole history is fetched again and replaced.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
from sqlalchemy import Engine, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from carney.archive import RawArchive
from carney.config import Settings
from carney.db.models import (
    CorporateAction,
    InsiderTxn,
    Issuer,
    IssuerTicker,
    PriceBar,
    PriceSeries,
    Security,
)
from carney.ingest.runs import Run
from carney.net.ratelimit import PostgresRateLimiter
from carney.net.sec import SecClient, SecHttpError
from carney.sources.congress import securities as congress_securities
from carney.sources.identifiers.mapping import relink
from carney.sources.prices.adjust import bar_flags, total_return_closes
from carney.sources.prices.base import (
    Action,
    Bar,
    History,
    NoPriceDataError,
    PriceProvider,
    ProviderError,
    QuotaExceededError,
)
from carney.sources.prices.tickers import (
    COMPANY_TICKERS_URL,
    ListedTicker,
    clean_ticker,
    parse_company_tickers,
)
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.ownership.classify import FLAG_OFF_MARKET
from carney.sources.sec.ownership.loader import refresh_issuer_tickers

logger = logging.getLogger(__name__)

SOURCE = "prices"
#: Bars before the configured start date fetched as well, so the first ones can be checked.
LEAD_DAYS = 30
#: Days of already stored bars fetched again, to notice revisions.
OVERLAP_DAYS = 10
#: Relative difference between a stored and a refetched close that counts as a revision.
REVISION_TOLERANCE = 0.01
#: Bars of the current day are only kept after this time (US Eastern): the close is final.
CLOSE_FINAL_AT = time(18, 0)
#: A provider is not asked again during a run after this many failures in a row.
MAX_CONSECUTIVE_ERRORS = 5
#: A filing's price this far outside the day's range counts as off (weighted averages over
#: several fills can stray a little).
RANGE_TOLERANCE = 0.15


@dataclass
class PricesContext:
    settings: Settings
    engine: Engine
    sessions: sessionmaker[Session]
    providers: list[PriceProvider]
    sec: SecClient | None = None
    archive: RawArchive | None = None
    #: Fixed clock (tests); None means the real time.
    now_override: datetime | None = None
    disabled: set[str] = field(default_factory=set)
    errors_in_a_row: dict[str, int] = field(default_factory=dict)

    def now(self) -> datetime:
        return self.now_override or datetime.now(EASTERN)

    def today(self) -> date:
        return self.now().astimezone(EASTERN).date()

    def last_complete_day(self) -> date:
        """The latest day whose close is final."""
        now = self.now().astimezone(EASTERN)
        return now.date() if now.time() >= CLOSE_FINAL_AT else now.date() - timedelta(days=1)

    def expected_last_bar(self) -> date:
        """The latest weekday whose close is final: a listed series should reach it."""
        day = self.last_complete_day()
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day

    @property
    def active_providers(self) -> list[PriceProvider]:
        return [p for p in self.providers if p.name not in self.disabled]

    @property
    def benchmarks(self) -> list[str]:
        return self.settings.prices.benchmarks


def build_providers(settings: Settings, engine: Engine) -> list[PriceProvider]:
    """The configured providers, in order; Tiingo only with an API key."""
    from carney.sources.prices.tiingo import TiingoProvider
    from carney.sources.prices.yahoo import YahooProvider

    prices = settings.prices
    providers: list[PriceProvider] = []
    for name in prices.providers:
        if name == "yahoo":
            limiter = PostgresRateLimiter(
                engine, "prices:yahoo", prices.yahoo_requests_per_hour / 3600
            )
            cache = settings.general.data_dir / "cache" / "yfinance"
            providers.append(YahooProvider(limiter, cache_dir=cache))
        elif name == "tiingo":
            if prices.tiingo_api_key is None:
                logger.info("tiingo has no API key (prices.tiingo_api_key): not used")
                continue
            limiter = PostgresRateLimiter(
                engine, "prices:tiingo", prices.tiingo_requests_per_hour / 3600
            )
            providers.append(TiingoProvider(prices.tiingo_api_key.get_secret_value(), limiter))
    return providers


@contextmanager
def open_prices(
    settings: Settings,
    engine: Engine,
    *,
    providers: list[PriceProvider] | None = None,
    sec: SecClient | None = None,
) -> Iterator[PricesContext]:
    own_providers = providers is None
    own_sec = sec is None
    providers = build_providers(settings, engine) if providers is None else providers
    sec = sec or SecClient.from_settings(settings, engine)
    try:
        yield PricesContext(
            settings=settings,
            engine=engine,
            sessions=sessionmaker(bind=engine, expire_on_commit=False),
            providers=providers,
            sec=sec,
            archive=RawArchive(settings.general.data_dir / "raw"),
        )
    finally:
        if own_providers:
            for provider in providers:
                provider.close()
        if own_sec:
            sec.close()


# --- securities ---------------------------------------------------------------------------------


def fetch_listing(ctx: PricesContext, run: Run) -> list[ListedTicker] | None:
    """SEC's current tickers, archived (ING-5); None when SEC can't be reached."""
    if ctx.sec is None:
        return None
    try:
        fetched = ctx.sec.get(COMPANY_TICKERS_URL)
    except (SecHttpError, httpx.HTTPError) as exc:
        logger.warning("could not fetch SEC's ticker list (using the last one): %s", exc)
        run.add(listing_failed=1)
        return None
    if fetched is None:
        run.add(listing_failed=1)
        return None
    if ctx.archive is not None:
        with ctx.sessions.begin() as session:
            ctx.archive.put(
                session,
                source="sec",
                url=fetched.url,
                content=fetched.content,
                content_type=fetched.content_type,
            )
    listing = parse_company_tickers(fetched.content)
    run.note(listed_tickers=len(listing))
    return listing


def reset_prices(session: Session, security_id: int) -> None:
    """Forget a security's prices (its ticker now belongs to another company)."""
    session.execute(delete(PriceBar).where(PriceBar.security_id == security_id))
    session.execute(delete(CorporateAction).where(CorporateAction.security_id == security_id))
    session.execute(delete(PriceSeries).where(PriceSeries.security_id == security_id))


def sync_securities(
    session: Session,
    listing: Sequence[ListedTicker] | None,
    *,
    today: date,
    benchmarks: Sequence[str],
) -> dict[str, int]:
    """Create and update securities from SEC's list, filings' tickers and the benchmarks."""
    counts = {"securities_added": 0, "tickers_reassigned": 0, "delisted": 0}
    benchmark_set = set(benchmarks)
    if listing is not None:
        ciks = sorted({row.cik for row in listing})
        issuer_by_cik = dict(
            session.execute(select(Issuer.cik, Issuer.id).where(Issuer.cik.in_(ciks))).all()
        )
        wanted = [r for r in listing if r.cik in issuer_by_cik or r.ticker in benchmark_set]

        primary = [
            {
                "issuer_id": issuer_by_cik[r.cik],
                "ticker": r.ticker,
                "source": "company_tickers",
                "first_seen": today,
                "last_seen": today,
            }
            for r in listing
            if r.primary and r.cik in issuer_by_cik
        ]
        if primary:
            stmt = pg_insert(IssuerTicker).values(primary)
            session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[
                        IssuerTicker.issuer_id,
                        IssuerTicker.ticker,
                        IssuerTicker.source,
                    ],
                    set_={
                        "last_seen": func.greatest(IssuerTicker.last_seen, stmt.excluded.last_seen)
                    },
                )
            )
            refresh_issuer_tickers(session, sorted({row["issuer_id"] for row in primary}))

        columns = ("issuer_id", "name", "exchange", "ticker_source", "listed", "is_primary")
        existing = {
            row.ticker: row
            for row in session.execute(
                select(
                    Security.id, Security.ticker, *(getattr(Security, c) for c in columns)
                ).where(Security.ticker.in_([r.ticker for r in wanted]))
            )
        }
        for r in wanted:
            issuer_id = issuer_by_cik.get(r.cik)
            values: dict[str, Any] = {
                "issuer_id": issuer_id,
                "name": r.name,
                "exchange": (r.exchange or "")[:16] or None,
                "ticker_source": "company_tickers",
                "listed": True,
                "is_primary": r.primary,
            }
            row = existing.get(r.ticker)
            if row is None:
                session.execute(insert(Security).values(ticker=r.ticker, **values))
                counts["securities_added"] += 1
                continue
            if row.issuer_id is not None and row.issuer_id != issuer_id:
                reset_prices(session, row.id)
                counts["tickers_reassigned"] += 1
            if any(getattr(row, c) != values[c] for c in columns):
                session.execute(update(Security).where(Security.id == row.id).values(values))

        # A company that is listed no longer needs the ticker guessed from its filings.
        listed_issuers = sorted({issuer_by_cik[r.cik] for r in wanted if r.cik in issuer_by_cik})
        session.execute(
            delete(Security).where(
                Security.ticker_source == "form345", Security.issuer_id.in_(listed_issuers)
            )
        )

        listed_now = [r.ticker for r in listing]
        counts["delisted"] = session.execute(
            update(Security)
            .where(
                Security.ticker_source == "company_tickers",
                Security.listed,
                Security.ticker.not_in(listed_now),
            )
            .values(listed=False)
        ).rowcount

    # Companies without a listed security: the ticker from their filings, if nobody else has it.
    taken = set(session.scalars(select(Security.ticker)))
    with_security = set(
        session.scalars(select(Security.issuer_id).where(Security.issuer_id.is_not(None)))
    )
    for issuer_id, name, raw_ticker in session.execute(
        select(Issuer.id, Issuer.name, Issuer.ticker)
        .where(Issuer.ticker.is_not(None))
        .order_by(Issuer.updated_at.desc())
    ).all():
        if issuer_id in with_security:
            continue
        symbol = clean_ticker(raw_ticker)
        if symbol is None or symbol in taken:
            continue
        session.execute(
            insert(Security).values(
                ticker=symbol,
                issuer_id=issuer_id,
                name=name,
                ticker_source="form345",
                listed=False,
                is_primary=True,
            )
        )
        taken.add(symbol)
        counts["securities_added"] += 1

    for symbol in benchmarks:
        if symbol not in taken:
            session.execute(
                insert(Security).values(
                    ticker=symbol, ticker_source="config", listed=True, is_primary=True
                )
            )
            taken.add(symbol)
            counts["securities_added"] += 1
    return counts


# --- fetching -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Due:
    security_id: int
    ticker: str
    listed: bool
    benchmark: bool


_DUE = text(
    """
    SELECT s.id, s.ticker, s.listed, s.ticker = ANY(:benchmarks) AS benchmark
    FROM security AS s
    LEFT JOIN price_series AS ps ON ps.security_id = s.id
    WHERE :everything
       OR ps.security_id IS NULL
       OR (ps.failures > 0 AND (ps.failures < 3 OR ps.attempted_at < :now - interval '7 days'))
       OR (ps.status = 'no_data' AND ps.attempted_at < :now
           - CASE WHEN s.listed THEN interval '7 days' ELSE interval '30 days' END)
       OR (ps.status = 'ok' AND (s.listed OR s.ticker = ANY(:benchmarks))
           AND ps.last_date < :expected AND ps.attempted_at < :now - interval '12 hours')
    ORDER BY s.ticker = ANY(:benchmarks) DESC, s.listed DESC, s.id
    """
)


def due_securities(
    session: Session,
    ctx: PricesContext,
    *,
    tickers: Sequence[str] | None = None,
    everything: bool = False,
) -> list[Due]:
    """Securities to update now: new ones, listed ones behind, and failures worth retrying."""
    if tickers:
        rows = session.execute(
            select(Security.id, Security.ticker, Security.listed)
            .where(Security.ticker.in_(list(tickers)))
            .order_by(Security.id)
        ).all()
        return [Due(i, t, listed, t in ctx.benchmarks) for i, t, listed in rows]
    rows = session.execute(
        _DUE,
        {
            "benchmarks": list(ctx.benchmarks),
            "everything": everything,
            "now": ctx.now(),
            "expected": ctx.expected_last_bar(),
        },
    ).all()
    return [Due(*row) for row in rows]


@dataclass
class _Attempt:
    history: History | None = None
    no_data: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _fetch(ctx: PricesContext, due: Due, start: date, end: date) -> _Attempt:
    attempt = _Attempt()
    providers = ctx.active_providers
    if not (due.listed or due.benchmark):
        providers = providers[:1]
    for provider in providers:
        try:
            attempt.history = provider.fetch(due.ticker, start, end)
        except NoPriceDataError as exc:
            attempt.no_data.append(f"{provider.name}: {exc}")
            ctx.errors_in_a_row[provider.name] = 0
            continue
        except QuotaExceededError as exc:
            attempt.errors.append(f"{provider.name}: {exc}")
            ctx.disabled.add(provider.name)
            logger.warning("%s quota used up; not asking it again in this run", provider.name)
            continue
        except ProviderError as exc:
            attempt.errors.append(f"{provider.name}: {exc}")
            count = ctx.errors_in_a_row.get(provider.name, 0) + 1
            ctx.errors_in_a_row[provider.name] = count
            if count >= MAX_CONSECUTIVE_ERRORS:
                ctx.disabled.add(provider.name)
                logger.warning(
                    "%s failed %d times in a row; not asking it again", provider.name, count
                )
            continue
        ctx.errors_in_a_row[provider.name] = 0
        cutoff = ctx.last_complete_day()
        attempt.history.bars = [b for b in attempt.history.bars if b.date <= cutoff]
        attempt.history.actions = [a for a in attempt.history.actions if a.date <= cutoff]
        if attempt.history.bars:
            return attempt
        attempt.no_data.append(f"{provider.name}: no complete days yet")
        attempt.history = None
    return attempt


def _stored_bars(session: Session, security_id: int, since: date) -> dict[date, Bar]:
    rows = session.execute(
        select(
            PriceBar.date,
            PriceBar.open,
            PriceBar.high,
            PriceBar.low,
            PriceBar.close,
            PriceBar.volume,
        ).where(PriceBar.security_id == security_id, PriceBar.date >= since)
    ).all()
    return {row[0]: Bar(*row) for row in rows}


def _stored_actions(session: Session, security_id: int) -> list[Action]:
    rows = session.execute(
        select(CorporateAction.date, CorporateAction.kind, CorporateAction.value).where(
            CorporateAction.security_id == security_id
        )
    ).all()
    return [Action(*row) for row in rows]


def _revised(stored: dict[date, Bar], fetched: Sequence[Bar]) -> bool:
    for bar in fetched:
        old = stored.get(bar.date)
        if (
            old is not None
            and old.close > 0
            and abs(bar.close / old.close - 1.0) > REVISION_TOLERANCE
        ):
            return True
    return False


def _write_bars(
    session: Session,
    security_id: int,
    bars: Sequence[Bar],
    flags: Sequence[list[str]],
    provider: str,
) -> None:
    if not bars:
        return
    rows = [
        {
            "security_id": security_id,
            "date": b.date,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "adj_close": b.close,
            "provider": provider,
            "flags": f,
        }
        for b, f in zip(bars, flags, strict=True)
    ]
    for chunk in range(0, len(rows), 1000):
        stmt = pg_insert(PriceBar).values(rows[chunk : chunk + 1000])
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[PriceBar.security_id, PriceBar.date],
                set_={
                    name: stmt.excluded[name]
                    for name in ("open", "high", "low", "close", "volume", "provider", "flags")
                },
            )
        )


def _write_actions(
    session: Session, security_id: int, actions: Sequence[Action], provider: str
) -> int:
    """Store new or changed actions; returns how many changed."""
    stored = {(a.date, a.kind): a.value for a in _stored_actions(session, security_id)}
    changed = [
        a
        for a in actions
        if (a.date, a.kind) not in stored
        or abs(stored[(a.date, a.kind)] - a.value) > 1e-9 * max(1.0, abs(a.value))
    ]
    if changed:
        stmt = pg_insert(CorporateAction).values(
            [
                {
                    "security_id": security_id,
                    "date": a.date,
                    "kind": a.kind,
                    "value": a.value,
                    "provider": provider,
                }
                for a in changed
            ]
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=[
                    CorporateAction.security_id,
                    CorporateAction.date,
                    CorporateAction.kind,
                ],
                set_={"value": stmt.excluded.value, "provider": stmt.excluded.provider},
            )
        )
    return len(changed)


def recompute_adjusted(session: Session, security_id: int) -> None:
    """Recompute ``adj_close`` for every bar after the splits or dividends changed."""
    rows = session.execute(
        select(PriceBar.date, PriceBar.close)
        .where(PriceBar.security_id == security_id)
        .order_by(PriceBar.date)
    ).all()
    if not rows:
        return
    dates = [d for d, _ in rows]
    adjusted = total_return_closes(
        dates, [c for _, c in rows], _stored_actions(session, security_id)
    )
    session.execute(
        update(PriceBar),
        [
            {"security_id": security_id, "date": d, "adj_close": a}
            for d, a in zip(dates, adjusted, strict=True)
        ],
    )


def _save_series(
    session: Session,
    security_id: int,
    now: datetime,
    *,
    status: str | None,
    provider: str | None = None,
    failed: bool = False,
    error: str | None = None,
) -> None:
    """Record an attempt. ``status`` None keeps a stored series' status (a new one is failed)."""
    summary = session.execute(
        select(
            func.min(PriceBar.date),
            func.max(PriceBar.date),
            func.count(),
            func.count().filter(func.cardinality(PriceBar.flags) > 0),
        ).where(PriceBar.security_id == security_id)
    ).one()
    values: dict[str, Any] = {
        "first_date": summary[0],
        "last_date": summary[1],
        "bars": summary[2],
        "flagged_bars": summary[3],
        "attempted_at": now,
        "error": error,
    }
    if provider is not None:
        values["provider"] = provider
    if not failed:
        values["succeeded_at"] = now
        values["failures"] = 0
    inserted = {"status": status or "failed", "failures": 1 if failed else 0, **values}
    stmt = pg_insert(PriceSeries).values(security_id=security_id, **inserted)
    set_: dict[str, Any] = dict(values)
    if status is not None:
        set_["status"] = status
    if failed:
        set_["failures"] = PriceSeries.failures + 1
    session.execute(stmt.on_conflict_do_update(index_elements=[PriceSeries.security_id], set_=set_))


def update_security(ctx: PricesContext, run: Run, due: Due, *, full: bool = False) -> str:
    """Bring one security up to date; returns the outcome (updated, unchanged, no_data,
    failed). No transaction is open while providers are asked."""
    full_start = ctx.settings.general.start_date - timedelta(days=LEAD_DAYS)
    end = ctx.today()
    with ctx.sessions() as session:
        series = session.get(PriceSeries, due.security_id)
        last_date = series.last_date if series is not None and series.status == "ok" else None
        incremental = last_date is not None and not full
        start = (
            last_date - timedelta(days=OVERLAP_DAYS) if last_date and incremental else full_start
        )
        stored = (
            _stored_bars(session, due.security_id, start - timedelta(days=OVERLAP_DAYS))
            if incremental
            else {}
        )

    attempt = _fetch(ctx, due, start, end)
    replace = not incremental
    if attempt.history is not None and incremental and _revised(stored, attempt.history.bars):
        logger.info("%s: stored prices no longer match; fetching all again", due.ticker)
        run.add(revised=1)
        replace = True
        attempt = _fetch(ctx, due, full_start, end)
        if attempt.history is None and not attempt.errors:
            attempt.errors.append("the full history could not be fetched again")
    now = ctx.now()

    with ctx.sessions.begin() as session:
        if attempt.history is None:
            if attempt.errors:
                run.add(failed=1)
                _save_series(
                    session,
                    due.security_id,
                    now,
                    status=None,
                    failed=True,
                    error="; ".join(attempt.errors + attempt.no_data)[:2000],
                )
                return "failed"
            if incremental:
                # Nothing since the last bar (a holiday, or the provider is behind).
                _save_series(session, due.security_id, now, status="ok")
                return "unchanged"
            run.add(no_data=1)
            _save_series(
                session,
                due.security_id,
                now,
                status="no_data",
                error="; ".join(attempt.no_data)[:2000] or None,
            )
            return "no_data"

        history = attempt.history
        if replace:
            session.execute(delete(PriceBar).where(PriceBar.security_id == due.security_id))
            session.execute(
                delete(CorporateAction).where(CorporateAction.security_id == due.security_id)
            )
            new_bars, previous = history.bars, None
        elif last_date is not None:
            new_bars = [b for b in history.bars if b.date > last_date]
            previous = stored.get(last_date)

        changed_actions = _write_actions(
            session, due.security_id, history.actions, history.provider
        )
        flags = bar_flags(
            new_bars,
            _stored_actions(session, due.security_id),
            jump_threshold=ctx.settings.prices.jump_threshold,
            previous=previous,
        )
        _write_bars(session, due.security_id, new_bars, flags, history.provider)
        if replace or changed_actions:
            recompute_adjusted(session, due.security_id)
        _save_series(session, due.security_id, now, status="ok", provider=history.provider)
        run.add(
            fetched=1,
            bars_added=len(new_bars),
            actions=changed_actions,
            flagged_bars=sum(1 for f in flags if f),
        )
        return "updated" if new_bars or changed_actions else "unchanged"


# --- checks against filings ---------------------------------------------------------------------

_CHECK_FILINGS = text(
    """
    WITH stats AS (
        SELECT s.id AS security_id,
               count(*) AS checked,
               count(*) FILTER (
                   WHERE t.price::float8 < coalesce(b.low, b.close) * (1 - :tolerance)
                      OR t.price::float8 > coalesce(b.high, b.close) * (1 + :tolerance)
               ) AS off
        FROM security AS s
        JOIN insider_txn AS t ON t.issuer_id = s.issuer_id
        JOIN filing AS f ON f.id = t.filing_id AND f.superseded_by_id IS NULL
        JOIN price_bar AS b ON b.security_id = s.id AND b.date = t.txn_date
        WHERE t.trade_type IN ('open_market_buy', 'open_market_sell')
          AND NOT t.is_derivative
          AND t.price > 0
          AND t.value IS NOT NULL  -- no price flag (implausible prices have no value)
        GROUP BY s.id
    ),
    target AS (
        SELECT ps.security_id,
               coalesce(st.checked, 0) AS checked,
               coalesce(st.off, 0) AS off,
               coalesce(st.checked >= 3 AND st.off * 2 > st.checked, false) AS mismatch
        FROM price_series AS ps
        LEFT JOIN stats AS st ON st.security_id = ps.security_id
    )
    UPDATE price_series AS ps
    SET trades_checked = target.checked, trades_off = target.off, mismatch = target.mismatch
    FROM target
    WHERE ps.security_id = target.security_id
      AND (ps.trades_checked, ps.trades_off, ps.mismatch)
          IS DISTINCT FROM (target.checked, target.off, target.mismatch)
    """
)


#: Flags single open-market trades priced outside the day's range (plus the tolerance) of every
#: security of the issuer with prices matching the filings: a typo in the filing, or a trade that
#: wasn't at market. Series that disagree with most filings are left out (their prices are the
#: suspects, see ``mismatch``), and flags no longer borne out are removed.
_FLAG_OFF_MARKET = text(
    """
    WITH checked AS (
        SELECT t.id,
               bool_and(
                   t.price::float8 < coalesce(b.low, b.close) * (1 - :tolerance)
                   OR t.price::float8 > coalesce(b.high, b.close) * (1 + :tolerance)
               ) AS off
        FROM insider_txn AS t
        JOIN filing AS f ON f.id = t.filing_id AND f.superseded_by_id IS NULL
        JOIN security AS s ON s.issuer_id = t.issuer_id
        JOIN price_series AS ps ON ps.security_id = s.id AND NOT ps.mismatch
        JOIN price_bar AS b ON b.security_id = s.id AND b.date = t.txn_date
        WHERE t.trade_type IN ('open_market_buy', 'open_market_sell')
          AND NOT t.is_derivative
          AND t.price > 0
          AND t.value IS NOT NULL
        GROUP BY t.id
    ),
    target AS (
        SELECT id, off FROM checked
        UNION ALL
        SELECT t.id, false
        FROM insider_txn AS t
        WHERE cardinality(t.flags) > 0
          AND CAST(:flag AS varchar) = ANY(t.flags)
          AND NOT EXISTS (SELECT 1 FROM checked AS c WHERE c.id = t.id)
    )
    UPDATE insider_txn AS t
    SET flags = CASE WHEN target.off THEN t.flags || ARRAY[CAST(:flag AS varchar)]
                     ELSE array_remove(t.flags, CAST(:flag AS varchar)) END
    FROM target
    WHERE t.id = target.id AND (CAST(:flag AS varchar) = ANY(t.flags)) IS DISTINCT FROM target.off
    """
)


@dataclass(frozen=True)
class FilingCheck:
    #: Series whose prices disagree with most filings.
    mismatched: int
    #: Open-market trades priced far outside the day's range.
    off_market: int


def check_against_filings(session: Session) -> FilingCheck:
    """Compare filings' open-market prices with each day's range (NF-R3): per series, and per
    trade (the ``off_market`` flag)."""
    session.execute(_CHECK_FILINGS, {"tolerance": RANGE_TOLERANCE})
    session.execute(_FLAG_OFF_MARKET, {"tolerance": RANGE_TOLERANCE, "flag": FLAG_OFF_MARKET})
    return FilingCheck(
        mismatched=session.scalar(select(func.count()).where(PriceSeries.mismatch)) or 0,
        off_market=session.scalar(
            select(func.count())
            .select_from(InsiderTxn)
            .where(
                func.cardinality(InsiderTxn.flags) > 0,
                InsiderTxn.flags.contains([FLAG_OFF_MARKET]),
            )
        )
        or 0,
    )


# --- runs ---------------------------------------------------------------------------------------


def update_prices(
    ctx: PricesContext,
    run: Run,
    *,
    tickers: Sequence[str] | None = None,
    full: bool = False,
    refresh_listing: bool = True,
) -> None:
    """The nightly job, or an update of some tickers (``full``: fetch all history again)."""
    run.note(stage="securities")
    listing = fetch_listing(ctx, run) if refresh_listing else None
    with ctx.sessions.begin() as session:
        run.add(**sync_securities(session, listing, today=ctx.today(), benchmarks=ctx.benchmarks))
        # 13F holdings point at securities: new ones (companies mapped from CUSIPs) get linked.
        run.add(cusip_links_changed=relink(session))
        # So do assets in Congress reports.
        run.add(asset_links_changed=congress_securities.link_securities(session))
    run.heartbeat(force=True)

    with ctx.sessions() as session:
        due = due_securities(session, ctx, tickers=tickers, everything=full and not tickers)
    run.note(stage="prices", due=len(due))
    for item in due:
        run.heartbeat()
        if not ctx.active_providers:
            run.note(stopped="every price provider is failing; the rest is retried next run")
            logger.warning("every price provider is failing; stopping")
            break
        try:
            update_security(ctx, run, item, full=full)
        except Exception as exc:  # one bad series must not stop the run
            logger.exception("prices for %s failed", item.ticker)
            run.add(failed=1)
            with ctx.sessions.begin() as session:
                _save_series(
                    session,
                    item.security_id,
                    ctx.now(),
                    status=None,
                    failed=True,
                    error=f"{type(exc).__name__}: {exc}"[:2000],
                )

    run.note(stage="checks")
    with ctx.sessions.begin() as session:
        checked = check_against_filings(session)
        run.note(mismatched=checked.mismatched, off_market=checked.off_market)
