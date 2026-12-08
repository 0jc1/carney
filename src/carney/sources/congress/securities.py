"""Reported assets to securities (ID-3, ID-4).

Congress reports name assets in words, sometimes with a ticker: "Apple Inc. - Common Stock
(AAPL)", "Invesco QQQ", "U.S. Treasury Bill". Each distinct asset (``congress_txn.asset_key``:
the stated ticker, else the name) gets one ``congress_asset_map`` row:

1. Collected from the rows with the most common spelling, its class, the rows reporting it and
   their latest trade date.
2. The operator's overrides win (ID-4).
3. Treasuries, bonds and crypto are not listed securities.
4. A stated ticker is checked against SEC's current ticker list (whose company name should agree
   with the asset's) and against the tickers companies used in their filings (a ticker can be
   reused by another company: ID-2). A listed ticker whose company's name differs is kept, at low
   confidence. An option maps to its underlying's ticker; its rows keep the class ``option``.
5. Without a ticker, the name is matched against SEC's list and the companies in the database,
   at low confidence.
6. The rest are unresolved, listed for review.

A mapped asset's company is created when it is new (the nightly price job then prices it), and
the asset is linked to the priced security of that ticker and company. Rows are joined to their
asset by ``asset_key``, so remapping never rewrites them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from carney.archive import RawArchive
from carney.db.models import CongressAssetMap, CongressAssetOverride
from carney.db.models.congress import MAPPED_ASSET, NOT_SECURITY, PENDING_ASSET, UNRESOLVED
from carney.sources.congress import assets
from carney.sources.identifiers.mapping import Directory, archived_listing, match_by_name
from carney.sources.identifiers.names import any_agree, words
from carney.sources.prices.tickers import sec_symbol
from carney.sources.sec.edgar import EASTERN

STATED, HISTORY, NAME, CLASS, OVERRIDE = (
    "stated_ticker",
    "ticker_history",
    "name",
    "class",
    "override",
)
HIGH, LOW = "high", "low"
#: Classes that are never a listed equity.
NOT_LISTED_CLASSES = frozenset({assets.GOVERNMENT, assets.BOND, assets.CRYPTO})

_TRAILING = re.compile(r"\s*(\[[A-Z]{2}\]|\([^()]*\)|[A-Z]+:\s*[A-Z.\-]+)\s*$")
_LEADING_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,6}\s+-\s+")
_SECURITY_WORDS = re.compile(
    r"\s*-?\s*\b(?:common stock|ordinary shares|class [a-z]\b(?: common stock| shares)?|"
    r"american depositary shares|sponsored ads|ads|new)\b.*$",
    re.IGNORECASE,
)


#: Names of private funds and partnerships.
_PRIVATE = re.compile(
    r"\b(?:L\.?P\.?|LLC|L\.L\.C\.|Fund|Partners|Ventures|Capital|Investors|BDC|QP|"
    r"Feeder|Offshore|Master)\b",
    re.IGNORECASE,
)


def company_name(asset_text: str | None) -> str | None:
    """The company part of an asset's text: "Apple Inc. - Common Stock (AAPL)" is "Apple Inc."."""
    if not asset_text:
        return None
    name = asset_text.strip()
    while True:
        shorter = _TRAILING.sub("", name)
        if shorter == name:
            break
        name = shorter
    name = _LEADING_TICKER.sub("", name)
    name = _SECURITY_WORDS.sub("", name).strip(" -,")
    return name or None


#: Words too common to say two names are the same company.
_GENERIC = frozenset(
    """
    AMERICA AMERICAN INTERNATIONAL GLOBAL NATIONAL UNITED GENERAL FIRST FINANCIAL BANCORP BANK
    ENERGY TECHNOLOGY CAPITAL HEALTH CARE SERVICES SYSTEMS INDUSTRIES RESOURCES PARTNER
    PROPERTIES REALTY MEDICAL PHARMACEUTICAL THERAPEUTIC SCIENCE COMMUNICATION COMMON STOCK
    SHARES INDEX ISHARES VANGUARD SPDR SELECT SECTOR STATE STREET INVESCO
    """.split()  # noqa: SIM905
)


def ticker_name_agrees(listed: str, names: list[str]) -> bool:
    """Whether a stated ticker's company, as SEC lists it, is the asset named: the first words
    agree, or the names share a distinctive word ("SCHWAB CHARLES CORP" and "Charles Schwab
    Corporation"). Looser than for CUSIPs: the filer stated the ticker."""
    if any_agree(listed, names):
        return True
    distinctive = {w for w in words(listed) if len(w) >= 4 and w not in _GENERIC}
    return any(distinctive & set(words(name)) for name in names)


@dataclass(frozen=True)
class Resolution:
    status: str
    method: str | None = None
    confidence: str | None = None
    ticker: str | None = None
    cik: str | None = None
    note: str | None = None


def resolve(
    asset_class: str | None,
    stated_ticker: str | None,
    asset_text: str | None,
    directory: Directory,
) -> Resolution:
    """What an asset is, from its class, stated ticker and name."""
    if asset_class in NOT_LISTED_CLASSES:
        return Resolution(NOT_SECURITY, CLASS, HIGH, note=f"{asset_class}: not a listed equity")
    names = [n for n in (company_name(asset_text), asset_text) if n]
    if stated_ticker:
        ticker = sec_symbol(stated_ticker)
        owner = directory.by_ticker.get(ticker)
        if owner is not None and ticker_name_agrees(owner.name, names):
            return Resolution(MAPPED_ASSET, STATED, HIGH, ticker, owner.cik)
        earlier = [
            cik
            for cik in sorted(directory.history.get(ticker, ()))
            if ticker_name_agrees(directory.name_of(cik) or "", names)
        ]
        if len(earlier) == 1:
            note = (
                "ticker not in SEC's current list"
                if owner is None
                else f"ticker now used by {owner.name}"
            )
            return Resolution(MAPPED_ASSET, HISTORY, HIGH, ticker, earlier[0], note)
        if owner is not None:
            return Resolution(
                MAPPED_ASSET,
                STATED,
                LOW,
                ticker,
                owner.cik,
                f"SEC's list names the ticker's company {owner.name}",
            )
        return Resolution(
            MAPPED_ASSET, STATED, LOW, ticker, note="ticker not in SEC's list of companies"
        )
    found = match_by_name(names, asset_text, directory)
    if found is not None:
        return Resolution(MAPPED_ASSET, NAME, LOW, found.ticker, found.cik, found.note)
    if asset_class in (assets.OTHER, assets.FUND) and _PRIVATE.search(asset_text or ""):
        # Private funds and partnerships: reported without a ticker.
        return Resolution(
            NOT_SECURITY,
            CLASS,
            LOW,
            note="a fund or partnership without a ticker: probably private",
        )
    return Resolution(UNRESOLVED, note="no ticker stated and no company of that name")


# --- collecting -----------------------------------------------------------------------------

_COLLECT = text(
    """
    INSERT INTO congress_asset_map AS m
        (asset_key, status, asset_text, stated_ticker, asset_class, rows, last_txn_date)
    SELECT t.asset_key, 'pending',
           mode() WITHIN GROUP (ORDER BY t.asset_text),
           mode() WITHIN GROUP (ORDER BY t.stated_ticker),
           mode() WITHIN GROUP (ORDER BY t.asset_class),
           count(*), max(t.txn_date)
    FROM congress_txn AS t
    GROUP BY t.asset_key
    ON CONFLICT (asset_key) DO UPDATE SET
        asset_text = excluded.asset_text,
        stated_ticker = excluded.stated_ticker,
        asset_class = excluded.asset_class,
        rows = excluded.rows,
        last_txn_date = excluded.last_txn_date,
        updated_at = now()
    WHERE (m.asset_text, m.stated_ticker, m.asset_class, m.rows, m.last_txn_date)
          IS DISTINCT FROM (excluded.asset_text, excluded.stated_ticker, excluded.asset_class,
                            excluded.rows, excluded.last_txn_date)
    RETURNING m.asset_key
    """
)
_GONE = text(
    """
    DELETE FROM congress_asset_map AS m
    WHERE NOT EXISTS (SELECT 1 FROM congress_txn AS t WHERE t.asset_key = m.asset_key)
      AND NOT EXISTS (SELECT 1 FROM congress_asset_override AS o WHERE o.asset_key = m.asset_key)
    """
)


def collect(session: Session) -> int:
    """Add the assets of new rows, refresh the others' counts; returns how many changed."""
    changed = len(session.scalars(_COLLECT).all())
    session.execute(_GONE)
    return changed


# --- writing ---------------------------------------------------------------------------------


def _write(
    session: Session, row: CongressAssetMap, found: Resolution, directory: Directory
) -> bool:
    """Store a resolution; True when the ticker, company or status changed."""
    issuer_id = (
        directory.issuer_id(session, found.cik, company_name(row.asset_text))
        if found.cik is not None
        else None
    )
    before = (row.status, row.ticker, row.issuer_id)
    row.status = found.status
    row.method = found.method
    row.confidence = found.confidence
    row.ticker = found.ticker
    row.issuer_id = issuer_id
    row.note = found.note
    if found.status != PENDING_ASSET and row.resolved_at is None:
        row.resolved_at = datetime.now(EASTERN)
    return before != (row.status, row.ticker, row.issuer_id)


def _override_resolution(override: CongressAssetOverride, directory: Directory) -> Resolution:
    if override.no_security:
        return Resolution(NOT_SECURITY, OVERRIDE, HIGH, note=override.note or "not a security")
    ticker = sec_symbol(override.ticker) if override.ticker else None
    cik = override.issuer_cik
    if cik is None and ticker is not None:
        if ticker in directory.by_ticker:
            cik = directory.by_ticker[ticker].cik
        elif len(directory.history.get(ticker, ())) == 1:
            (cik,) = directory.history[ticker]
    return Resolution(MAPPED_ASSET, OVERRIDE, HIGH, ticker, cik, override.note or "override")


def map_assets(
    session: Session, directory: Directory, keys: Iterable[str] | None = None
) -> dict[str, int]:
    """Collect assets, then resolve each again (or only those of ``keys``, without collecting),
    overrides first: SEC's list and the companies known change, and resolving is cheap. Then
    link securities. Returns counts."""
    counts = {"assets_collected": collect(session) if keys is None else 0, "assets_changed": 0}
    overrides = {o.asset_key: o for o in session.scalars(select(CongressAssetOverride))}
    stmt = select(CongressAssetMap)
    if keys is not None:
        stmt = stmt.where(CongressAssetMap.asset_key.in_(list(keys)))
    for row in session.scalars(stmt.order_by(CongressAssetMap.asset_key)):
        override = overrides.get(row.asset_key)
        if override is not None:
            found = _override_resolution(override, directory)
        else:
            found = resolve(row.asset_class, row.stated_ticker, row.asset_text, directory)
        if _write(session, row, found, directory):
            counts["assets_changed"] += 1
    session.flush()
    counts["asset_links_changed"] = link_securities(session)
    return counts


def map_with_archive(
    session: Session, archive: RawArchive, today: date, **kwargs
) -> dict[str, int]:
    """``map_assets`` with SEC's ticker list as last archived (the price job fetches it)."""
    directory = Directory.load(session, archived_listing(session, archive), today)
    return map_assets(session, directory, **kwargs)


_LINK = text(
    """
    WITH wanted AS (
        SELECT m.asset_key,
               CASE WHEN m.status = 'mapped' THEN
                   (SELECT s.id FROM security AS s
                    WHERE s.ticker = m.ticker
                      AND (s.issuer_id = m.issuer_id
                           OR (m.issuer_id IS NULL AND s.issuer_id IS NULL))
                    ORDER BY s.id LIMIT 1)
               END AS security_id
        FROM congress_asset_map AS m
        WHERE m.status = 'mapped' OR m.security_id IS NOT NULL
    )
    UPDATE congress_asset_map AS m SET security_id = w.security_id, updated_at = now()
    FROM wanted AS w
    WHERE m.asset_key = w.asset_key AND m.security_id IS DISTINCT FROM w.security_id
    """
)


def link_securities(session: Session) -> int:
    """Point each mapped asset at its priced security: the same ticker and company (or, for a
    ticker of no known company, a security of no company: a benchmark fund). Returns how many
    links changed."""
    return session.execute(_LINK).rowcount


def coverage(session: Session) -> dict[str, int]:
    """Rows by what their asset maps to, for the status page."""
    rows = session.execute(
        select(CongressAssetMap.status, func.sum(CongressAssetMap.rows)).group_by(
            CongressAssetMap.status
        )
    ).all()
    found = {status: int(n or 0) for status, n in rows}
    found["linked"] = int(
        session.scalar(
            select(func.sum(CongressAssetMap.rows)).where(CongressAssetMap.security_id.is_not(None))
        )
        or 0
    )
    return found
