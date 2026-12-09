"""Link Form 144 notices to the Form 4 sales that followed them (144-2).

A sale counts against a notice when it is an open-market sale on a current Form 4 (amended
filings use their latest version), of the same company, by the notice's seller, dated from
``WINDOW_BEFORE`` days before the notice to the end of its window: Rule 144 lets the seller sell
within three months of the notice, so the window ends ``WINDOW_DAYS`` after the approximate sale
date. The seller is matched by CIK (the notice's reporting owner is a Form 4 owner). A notice
whose seller has no Form 4 in the company by CIK is matched by name within the company, at lower
confidence. Each sale counts once, against the earliest notice that covers it, and only up to the
shares the notice still has left.

Matching runs again for a company whenever its notices or Form 4s are loaded, so links follow
amendments and late filings. Whether a sale followed (matched, partial, none yet, expired) is
worked out when read, from the links and today's date.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import Filer, Filing, FilingOwner, InsiderTxn, Notice144, Notice144Match
from carney.sources.sec.ownership.classify import OPEN_MARKET_SELL

WINDOW_BEFORE = timedelta(days=5)
WINDOW_DAYS = timedelta(days=90)
#: A notice counts as matched once sales cover this share of it.
MATCHED_SHARE = Decimal("0.95")
CIK, NAME = "cik", "name"

_WORD_RE = re.compile(r"[A-Z]+")


def name_key(name: str | None) -> frozenset[str]:
    """Words of a person's name, without initials or suffixes: "Satjiv Chahil" and "CHAHIL
    SATJIV S" give the same key."""
    words = _WORD_RE.findall((name or "").upper())
    return frozenset(w for w in words if len(w) > 1 and w not in {"JR", "SR", "II", "III", "IV"})


def names_match(a: str | None, b: str | None) -> bool:
    ka, kb = name_key(a), name_key(b)
    if len(ka) < 2 or len(kb) < 2:
        return False
    return ka <= kb or kb <= ka


def match_issuers(session: Session, issuer_ids: Sequence[int]) -> int:
    """Link every current notice of these companies to the sales that followed it; returns the
    number of links. Does not commit."""
    if not issuer_ids:
        return 0
    notices = session.execute(
        select(Notice144, Filing.accepted_at, Filing.accession)
        .join(Filing, Filing.id == Notice144.filing_id)
        .where(Notice144.issuer_id.in_(list(issuer_ids)), Filing.superseded_by_id.is_(None))
        .order_by(Notice144.public_date, Filing.accepted_at.nulls_last(), Filing.accession)
    ).all()
    if not notices:
        return 0
    notice_issuers = sorted({n.issuer_id for n, *_ in notices})
    session.execute(
        delete(Notice144Match).where(
            Notice144Match.notice_filing_id.in_(
                select(Notice144.filing_id).where(Notice144.issuer_id.in_(notice_issuers))
            )
        )
    )
    sales = session.execute(
        select(InsiderTxn, FilingOwner.filer_id, Filer.name)
        .join(Filing, Filing.id == InsiderTxn.filing_id)
        .join(FilingOwner, FilingOwner.filing_id == InsiderTxn.filing_id)
        .join(Filer, Filer.id == FilingOwner.filer_id)
        .where(
            InsiderTxn.issuer_id.in_(notice_issuers),
            InsiderTxn.trade_type == OPEN_MARKET_SELL,
            InsiderTxn.is_holding.is_(False),
            InsiderTxn.txn_date.is_not(None),
            InsiderTxn.shares > 0,
            Filing.superseded_by_id.is_(None),
        )
        .order_by(InsiderTxn.txn_date, InsiderTxn.id)
    ).all()
    # Per company: each sale once, with every owner of its filing.
    by_issuer: dict[int, dict[int, tuple[InsiderTxn, set[int], list[str]]]] = defaultdict(dict)
    for txn, filer_id, filer_name in sales:
        found = by_issuer[txn.issuer_id].setdefault(txn.id, (txn, set(), []))
        found[1].add(filer_id)
        found[2].append(filer_name)
    rows: list[dict] = []
    used: set[int] = set()
    for notice, *_ in notices:
        txns = by_issuer.get(notice.issuer_id, {})
        by_cik = notice.seller_filer_id is not None and any(
            notice.seller_filer_id in owners for _, owners, _ in txns.values()
        )
        left = notice.shares
        for txn_id, (txn, owners, names) in txns.items():
            if txn_id in used or not (notice.window_start <= txn.txn_date <= notice.window_end):
                continue
            if by_cik:
                if notice.seller_filer_id not in owners:
                    continue
                method = CIK
            elif any(names_match(notice.seller_name, n) for n in names):
                method = NAME
            else:
                continue
            counted = txn.shares if left is None else min(txn.shares, left)
            if counted <= 0:
                break
            used.add(txn_id)
            rows.append(
                {
                    "notice_filing_id": notice.filing_id,
                    "txn_id": txn_id,
                    "method": method,
                    "shares": counted,
                }
            )
            if left is not None:
                left -= counted
                if left <= 0:
                    break
    if rows:
        session.execute(insert(Notice144Match), rows)
    return len(rows)


def matched_shares():
    """Shares of a notice covered by sales (a correlated subquery on ``Notice144``)."""
    return (
        select(func.coalesce(func.sum(Notice144Match.shares), 0))
        .where(Notice144Match.notice_filing_id == Notice144.filing_id)
        .correlate(Notice144)
        .scalar_subquery()
    )


def match_status(matched, today):
    """matched | partial | open (no sale yet, the window still open) | expired (no sale in the
    window). A notice without a share count is matched by any sale."""
    return case(
        (
            (matched > 0)
            & (Notice144.shares.is_(None) | (matched >= Notice144.shares * MATCHED_SHARE)),
            "matched",
        ),
        (matched > 0, "partial"),
        (Notice144.window_end < today, "expired"),
        else_="open",
    )
