"""13F templates (BT-2b, BT-2c, BT-2d) and their "as-held" comparison (BT-9).

Every template reads reports as they were known on the decision day (``carney.backtest.data13f``):
a report counts from the day it was filed, an amendment from its own filing date, and a manager
that filed late is missing until it filed. 13F filings carry no acceptance time in bulk data, so
positions are entered at the first open after the filed date.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from pydantic import Field, field_validator
from sqlalchemy import select, text

from carney.backtest import data13f
from carney.backtest.interface import (
    UNRESOLVED,
    DataContext,
    Decision,
    Item,
    RunParams,
    Strategy,
    register,
)
from carney.db.models import Filer
from carney.sources.sec.form13f.ingest import SOURCE as FORM13F_SOURCE

Weighting = Literal["as_weighted", "scaled"]

WEIGHTING_HELP = (
    "as_weighted: each holding's share of the report, so the weight of holdings that can't be "
    "priced stays in cash; scaled: the priced holdings scaled up to 100%"
)


def _cik(value: object) -> str:
    """A CIK, zero-padded: from text or a number (as the CLI parses it)."""
    digits = str(value).strip() if isinstance(value, str | int) else ""
    if not digits.isdigit() or len(digits) > 10:
        raise ValueError(f"not a CIK: {value!r}")
    return digits.zfill(10)


class FundParams(RunParams):
    manager: Annotated[str, Field(description="The manager's CIK", min_length=1)]
    weighting: Annotated[Weighting, Field(description=WEIGHTING_HELP)] = "as_weighted"
    max_holdings: Annotated[
        int,
        Field(ge=0, le=5000, description="Copy only the largest holdings (0: all of them)"),
    ] = 0

    @field_validator("manager", mode="before")
    @classmethod
    def _manager(cls, value: object) -> str:
        return _cik(value)


class MultiFundParams(RunParams):
    managers: Annotated[
        list[str], Field(description="The managers' CIKs", min_length=1, max_length=50)
    ]
    fund_weighting: Annotated[
        Literal["equal", "aum", "consensus"],
        Field(
            description="equal: each fund's portfolio counts the same; aum: in proportion to "
            "each fund's long holdings; consensus: each security by how many funds hold it"
        ),
    ] = "equal"
    weighting: Annotated[Weighting, Field(description=WEIGHTING_HELP)] = "as_weighted"
    max_holdings: Annotated[
        int,
        Field(ge=0, le=5000, description="Hold only the largest combined weights (0: all)"),
    ] = 0

    @field_validator("managers", mode="before")
    @classmethod
    def _managers(cls, value: object) -> list[str]:
        values = value if isinstance(value, list) else [value]
        return list(dict.fromkeys(_cik(v) for v in values))


class ConsensusParams(RunParams):
    top_n: Annotated[int, Field(ge=1, le=500, description="Securities held")] = 20
    weighting: Annotated[
        Literal["equal", "value"],
        Field(description="equal, or by the managers' combined dollars in each"),
    ] = "equal"
    min_aum: Annotated[
        float,
        Field(ge=0, description="Count only managers with at least this much in long holdings"),
    ] = 0.0
    days_after_quarter: Annotated[
        int,
        Field(
            ge=1,
            le=180,
            description="Days after the quarter end to count the reports filed so far (the "
            "filing deadline is 45); entry is at the next open",
        ),
    ] = 45
    priced_only: Annotated[
        bool,
        Field(
            description="Rank only securities with a ticker (otherwise unmapped ones take "
            "places and are reported as unresolved)"
        ),
    ] = False


@dataclass(frozen=True)
class _Weighted:
    key: str
    security_id: int | None
    label: str | None
    weight: float
    dollars: float


def _items(holdings: list[_Weighted], max_holdings: int) -> tuple[Item, ...]:
    chosen = sorted(holdings, key=lambda h: (-h.weight, h.key))
    if max_holdings:
        chosen = chosen[:max_holdings]
    total = sum(h.weight for h in chosen)
    return tuple(
        Item(
            security_id=h.security_id,
            weight=h.weight / total if total > 0 else 0.0,
            value=h.dollars,
            label=h.label,
            skip=None if h.security_id is not None else UNRESOLVED,
        )
        for h in chosen
    )


def _label(p: data13f.Position | data13f.Consensus) -> str | None:
    return p.ticker if p.security_id is not None else (p.name or p.key[2:])


def _managers(ctx: DataContext, ciks: list[str]) -> dict[str, int]:
    found = dict(ctx.session.execute(select(Filer.cik, Filer.id).where(Filer.cik.in_(ciks))).all())
    missing = [c for c in ciks if c not in found]
    if missing:
        raise ValueError(f"no 13F filer with CIK {', '.join(missing)}")
    return found


def _accepted(times: list[datetime | None]) -> datetime | None:
    if not times or any(t is None for t in times):
        return None
    return max(t for t in times if t is not None)


class _Form13F(Strategy):
    """Decisions are computed once per run and reused for "as-held"."""

    sources = (FORM13F_SOURCE,)

    def __init__(self) -> None:
        self._decisions: list[Decision] | None = None

    def decisions(self, ctx: DataContext, params: RunParams) -> Iterable[Decision]:
        if self._decisions is None:
            if data13f.NOT_POINT_IN_TIME not in ctx.notes:
                ctx.notes.append(data13f.NOT_POINT_IN_TIME)
            self._decisions = sorted(self._compute(ctx, params), key=lambda d: d.public_date)
        return self._decisions

    def _compute(self, ctx: DataContext, params: RunParams) -> Iterable[Decision]:
        raise NotImplementedError

    def as_held(self, ctx: DataContext, params: RunParams) -> Iterable[Decision] | None:
        """Each quarter's holdings, in the last version the copier saw, entered at the quarter
        end: what holding them all along returned."""
        last: dict[date, Decision] = {}
        for d in self.decisions(ctx, params):
            if d.as_of is not None:
                last[d.as_of] = d
        return [last[q] for q in sorted(last)]


@register
class FundCopy(_Form13F):
    name = "fund_copy"
    title = "Copy a fund"
    description = (
        "Holds what one manager's latest 13F report holds, in its proportions, rebalancing at the "
        "first open after each new report or amendment is filed. Long positions only; options are "
        "left out."
    )
    Params = FundParams

    def _compute(self, ctx: DataContext, params: FundParams) -> Iterable[Decision]:  # type: ignore[override]
        manager_id = _managers(ctx, [params.manager])[params.manager]
        timeline = data13f.timelines(ctx.session, [manager_id])[manager_id]
        for day, quarter, filings in timeline.changes(ctx.start, ctx.end):
            positions = data13f.positions(ctx.session, filings)
            total = sum(p.dollars for p in positions)
            weighted = [
                _Weighted(p.key, p.security_id, _label(p), p.dollars / total, p.dollars)
                for p in positions
            ]
            yield Decision(
                public_date=day,
                accepted_at=timeline.accepted(filings, day),
                kind="target",
                items=_items(weighted, params.max_holdings),
                ref=" ".join(reversed(timeline.accessions(filings))),
                as_of=quarter,
                normalize=params.weighting == "scaled",
            )


@register
class MultiFundCopy(_Form13F):
    name = "multi_fund_copy"
    title = "Copy several funds"
    description = (
        "Combines the latest 13F reports of several managers, weighting each fund equally, by "
        "its size, or each security by how many of the funds hold it. Rebalances at the first "
        "open after any of them files."
    )
    Params = MultiFundParams

    def _compute(self, ctx: DataContext, params: MultiFundParams) -> Iterable[Decision]:  # type: ignore[override]
        ids = list(_managers(ctx, params.managers).values())
        lines = data13f.timelines(ctx.session, ids)
        days: dict[date, list[int]] = defaultdict(list)
        for m, line in lines.items():
            for day, _, _ in line.changes(ctx.start, ctx.end):
                days[day].append(m)
        cache: dict[frozenset[int], list[data13f.Position]] = {}
        for day in sorted(days):
            reports = {m: line.latest(day) for m, line in lines.items()}
            current = {m: r for m, r in reports.items() if r is not None}
            portfolios = {}
            for m, (_, filings) in current.items():
                if filings not in cache:
                    cache[filings] = data13f.positions(ctx.session, filings)
                portfolios[m] = cache[filings]
            weighted = _combine(portfolios, params.fund_weighting)
            if not weighted:
                continue
            changed = days[day]
            yield Decision(
                public_date=day,
                accepted_at=_accepted(
                    [lines[m].accepted(current[m][1], day) for m in changed if m in current]
                ),
                kind="target",
                items=_items(weighted, params.max_holdings),
                ref=" ".join(
                    a
                    for m in changed
                    if m in current
                    for a in reversed(lines[m].accessions(current[m][1]))
                ),
                as_of=max(q for q, _ in current.values()),
                normalize=params.weighting == "scaled",
            )


def _combine(portfolios: dict[int, list[data13f.Position]], how: str) -> list[_Weighted]:
    """One portfolio from several: weights summing to 1."""
    totals = {m: sum(p.dollars for p in ps) for m, ps in portfolios.items()}
    funds = [m for m, t in totals.items() if t > 0]
    if not funds:
        return []
    grand = sum(totals[m] for m in funds)
    weight: dict[str, float] = defaultdict(float)
    dollars: dict[str, float] = defaultdict(float)
    holders: dict[str, int] = defaultdict(int)
    first: dict[str, data13f.Position] = {}
    for m in funds:
        for p in portfolios[m]:
            first.setdefault(p.key, p)
            dollars[p.key] += p.dollars
            holders[p.key] += 1
            if how == "equal":
                weight[p.key] += p.dollars / totals[m] / len(funds)
            elif how == "aum":
                weight[p.key] += p.dollars / grand
    if how == "consensus":
        count = sum(holders.values())
        weight = defaultdict(float, {k: n / count for k, n in holders.items()})
    return [
        _Weighted(k, first[k].security_id, _label(first[k]), w, dollars[k])
        for k, w in weight.items()
    ]


_QUARTERS = text(
    "SELECT DISTINCT quarter FROM filing_13f WHERE report_type <> 'notice' ORDER BY quarter"
)


@register
class ConsensusTopN(_Form13F):
    name = "consensus_top_n"
    title = "13F consensus top N"
    description = (
        "Each quarter, a set number of days after its end, holds the securities held by the most "
        "managers among the 13F reports filed by then (late filers aren't counted). Equal or "
        "value weights; rebalances once a quarter."
    )
    Params = ConsensusParams

    def _compute(self, ctx: DataContext, params: ConsensusParams) -> Iterable[Decision]:  # type: ignore[override]
        lag = timedelta(days=params.days_after_quarter)
        quarters = list(ctx.session.scalars(_QUARTERS))
        # The quarter already counted when the run starts, decided the day before.
        before = [q for q in quarters if q + lag < ctx.start]
        dated = [(ctx.start - timedelta(days=1), before[-1])] if before else []
        dated += [(q + lag, q) for q in quarters if ctx.start <= q + lag <= ctx.end]
        for day, quarter in dated:
            found, managers = data13f.consensus(
                ctx.session,
                quarter,
                day,
                top=params.top_n,
                min_aum=params.min_aum,
                priced_only=params.priced_only,
            )
            if not found:
                continue
            if params.weighting == "value":
                total = sum(c.dollars for c in found)
                weights = [c.dollars / total for c in found]
            else:
                weights = [1 / len(found)] * len(found)
            yield Decision(
                public_date=day,
                accepted_at=None,
                kind="target",
                items=tuple(
                    Item(
                        security_id=c.security_id,
                        weight=w,
                        value=c.dollars,
                        label=_label(c),
                        skip=None if c.security_id is not None else UNRESOLVED,
                    )
                    for c, w in zip(found, weights, strict=True)
                ),
                ref=f"13F {quarter.isoformat()}: {managers} managers",
                as_of=quarter,
                # Unpriced places' weight goes to the rest, so the portfolio stays invested.
                normalize=True,
            )
