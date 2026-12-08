"""Insider clusters (AN-1).

An issuer *clusters* when, within ``window_days`` by public date:

- at least ``min_insiders`` distinct insiders made open-market purchases totaling at least
  ``min_value`` dollars, or
- one CEO or CFO bought at least ``ceo_cfo_value`` dollars.

Only open-market purchases of shares (not derivatives) with a dollar value count, from the
current version of each filing. Trades under a Rule 10b5-1 plan, and owners who are only 10%
holders (not officers, directors or "other"), are left out unless the rule includes them. A
filing's value is counted once whatever the number of owners on it (F4-5).

A cluster is dated by the filing that completed it, so it is known exactly when that filing became
public: a backtest can act on it then, and later purchases don't move it earlier. After a cluster,
the issuer can't cluster again until ``window_days`` have passed.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from carney.analytics.roles import CEO, CFO, chief_roles
from carney.config import ClusterSettings

CLUSTER, CHIEF = "insiders", "ceo_cfo"


@dataclass(frozen=True)
class Rule:
    min_insiders: int = 3
    min_value: float = 250_000
    window_days: int = 30
    ceo_cfo_value: float = 100_000
    include_planned: bool = False
    include_ten_percent: bool = False

    @classmethod
    def of(cls, settings: ClusterSettings) -> Rule:
        return cls(**settings.model_dump())


@dataclass(frozen=True)
class Buyer:
    filer_id: int
    name: str
    #: ceo and/or cfo.
    chief: frozenset[str] = frozenset()
    title: str | None = None


@dataclass(frozen=True)
class BuyEvent:
    """One filing's open-market purchases in one issuer."""

    filing_id: int
    accession: str
    url: str | None
    issuer_id: int
    public_date: date
    accepted_at: datetime | None
    value: float
    buyers: tuple[Buyer, ...]

    @property
    def order(self) -> tuple:
        return (self.public_date, self.accepted_at is None, self.accepted_at or 0, self.filing_id)


@dataclass
class Cluster:
    issuer_id: int
    #: The filing that completed the cluster: when it became public.
    public_date: date
    accepted_at: datetime | None
    #: insiders | ceo_cfo | both
    trigger: str
    #: Distinct insiders and dollars bought in the window up to the completing filing.
    insiders: int
    value: float
    #: The window's first public date.
    first_date: date
    events: list[BuyEvent] = field(default_factory=list)

    @property
    def completing(self) -> BuyEvent:
        return self.events[-1]

    @property
    def chiefs(self) -> list[str]:
        """Names of the CEOs and CFOs who bought in the window."""
        return sorted({b.name for e in self.events for b in e.buyers if b.chief})


def find(events: Iterable[BuyEvent], rule: Rule) -> list[Cluster]:
    """Clusters among the events (any order), by issuer, in public order."""
    by_issuer: dict[int, list[BuyEvent]] = defaultdict(list)
    for e in events:
        if e.buyers:
            by_issuer[e.issuer_id].append(e)
    window = timedelta(days=rule.window_days - 1)
    found = []
    for issuer_id, issuer_events in by_issuer.items():
        recent: deque[BuyEvent] = deque()
        last_cluster: date | None = None
        for e in sorted(issuer_events, key=lambda e: e.order):
            recent.append(e)
            while recent[0].public_date < e.public_date - window:
                recent.popleft()
            if last_cluster is not None and e.public_date <= last_cluster + window:
                continue
            insiders = {b.filer_id for r in recent for b in r.buyers}
            value = sum(r.value for r in recent)
            many = len(insiders) >= rule.min_insiders and value >= rule.min_value
            chief = False
            if rule.ceo_cfo_value > 0:
                per_chief: dict[int, float] = defaultdict(float)
                for r in recent:
                    chiefs = [b for b in r.buyers if b.chief & {CEO, CFO}]
                    for b in chiefs:
                        # A joint filing's value is split among its chiefs, not counted twice.
                        per_chief[b.filer_id] += r.value / len(chiefs)
                chief = any(v >= rule.ceo_cfo_value for v in per_chief.values())
            if not (many or chief):
                continue
            last_cluster = e.public_date
            found.append(
                Cluster(
                    issuer_id=issuer_id,
                    public_date=e.public_date,
                    accepted_at=e.accepted_at,
                    trigger="both" if many and chief else (CLUSTER if many else CHIEF),
                    insiders=len(insiders),
                    value=value,
                    first_date=recent[0].public_date,
                    events=list(recent),
                )
            )
    return sorted(found, key=lambda c: (c.public_date, c.issuer_id))


_BUYS = text(
    """
    SELECT f.id, f.accession, f.url, t.issuer_id, f.public_date, f.accepted_at,
        sum(t.value)::float8 AS value
    FROM insider_txn AS t
    JOIN filing AS f ON f.id = t.filing_id
    WHERE t.trade_type = 'open_market_buy'
      AND NOT t.is_derivative
      AND t.value IS NOT NULL
      AND (:include_planned OR NOT t.is_10b5_1)
      AND f.superseded_by_id IS NULL
      AND t.public_date BETWEEN :since AND :until
      AND (CAST(:issuer_id AS bigint) IS NULL OR t.issuer_id = :issuer_id)
    GROUP BY f.id, t.issuer_id
    """
)

_OWNERS = text(
    """
    SELECT o.filing_id, o.filer_id, p.name, o.is_director, o.is_officer,
        o.is_ten_percent_owner, o.is_other, o.officer_title
    FROM filing_owner AS o
    JOIN filer AS p ON p.id = o.filer_id
    WHERE o.filing_id = ANY(:ids)
    """
)


def buy_events(
    session: Session,
    since: date,
    until: date,
    rule: Rule,
    *,
    issuer_id: int | None = None,
) -> list[BuyEvent]:
    rows = session.execute(
        _BUYS,
        {
            "since": since,
            "until": until,
            "include_planned": rule.include_planned,
            "issuer_id": issuer_id,
        },
    ).all()
    buyers: dict[int, list[Buyer]] = defaultdict(list)
    ids = [r.id for r in rows]
    for start in range(0, len(ids), 10_000):
        for o in session.execute(_OWNERS, {"ids": ids[start : start + 10_000]}):
            ten_percent_only = o.is_ten_percent_owner and not (
                o.is_director or o.is_officer or o.is_other
            )
            if ten_percent_only and not rule.include_ten_percent:
                continue
            chief = chief_roles(o.officer_title) if o.is_officer else frozenset()
            buyers[o.filing_id].append(Buyer(o.filer_id, o.name, chief, o.officer_title))
    return [
        BuyEvent(
            filing_id=r.id,
            accession=r.accession,
            url=r.url,
            issuer_id=r.issuer_id,
            public_date=r.public_date,
            accepted_at=r.accepted_at,
            value=r.value,
            buyers=tuple(sorted(buyers.get(r.id, ()), key=lambda b: b.filer_id)),
        )
        for r in rows
    ]


def clusters(
    session: Session,
    since: date,
    until: date,
    rule: Rule,
    *,
    issuer_id: int | None = None,
) -> list[Cluster]:
    """Clusters completed between two public dates (inclusive). Purchases from the window before
    ``since`` count towards them, as they would have at the time."""
    lead = since - timedelta(days=2 * rule.window_days)
    events = buy_events(session, lead, until, rule, issuer_id=issuer_id)
    return [c for c in find(events, rule) if c.public_date >= since]
