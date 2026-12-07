"""Tickers as of a date (ID-2): ``issuer_ticker`` records when each of a company's tickers was
seen, in its filings and in SEC's list, so a ticker that changed or was reused resolves to what
it was on the day."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from carney.db.models import IssuerTicker


def ticker_as_of(session: Session, issuer_id: int, day: date) -> str | None:
    """The company's ticker on ``day``: one seen around that day, else the latest seen before
    it, else the first seen after it."""
    rows = session.execute(
        select(IssuerTicker.ticker, IssuerTicker.first_seen, IssuerTicker.last_seen).where(
            IssuerTicker.issuer_id == issuer_id
        )
    ).all()
    if not rows:
        return None
    covering = [r for r in rows if r.first_seen <= day <= r.last_seen]
    if covering:
        return max(covering, key=lambda r: (r.first_seen, r.ticker)).ticker
    before = [r for r in rows if r.last_seen < day]
    if before:
        return max(before, key=lambda r: (r.last_seen, r.ticker)).ticker
    return min(rows, key=lambda r: (r.first_seen, r.ticker)).ticker
