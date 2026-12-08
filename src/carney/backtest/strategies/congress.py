"""Congress template (BT-2e): copy members' purchases from each report's filing date.

A member's trade is public when its report (PTR) is filed, not when it was made (BT-1), so each
purchase is bought at the first open after the filing date. "As held" buys the same purchases at
the first open on or after the trade date instead: what the member got and no copier could,
which shows what the reporting delay costs.

Amounts are ranges (CG-3). With value sizing, a position's weight comes from the range's lower
bound or its midpoint (an open-ended "over $X" counts as X), or every purchase weighs the same.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import and_, exists, select

from carney.backtest.interface import (
    UNRESOLVED,
    DataContext,
    Decision,
    EventParams,
    Item,
    Strategy,
    register,
)
from carney.db.models import CongressAssetMap, CongressTxn, Filing, Politician, PoliticianTerm
from carney.sources.congress.house.ingest import SOURCE as HOUSE_SOURCE
from carney.sources.congress.loader import current_rows
from carney.sources.congress.senate.ingest import SOURCE as SENATE_SOURCE

NOT_POINT_IN_TIME = (
    "Congress reports and their filing dates are as known on each decision day, but amendments, "
    "rows corrected or entered by hand, and which security an asset is use today's knowledge."
)
OPEN_ENDED = (
    'Some purchases were reported as open-ended ("over $X"): their amount counts as X when '
    "sizing by value."
)

AssetClass = Literal["stock", "etf", "option", "fund", "other"]
Owner = Literal["self", "spouse", "joint", "dependent"]


class CongressParams(EventParams):
    members: Annotated[
        list[str],
        Field(
            description="Members to copy, by Bioguide ID (e.g. P000197); empty: every member "
            "matching the chamber and party"
        ),
    ] = Field(default_factory=list)
    chamber: Annotated[
        Literal["any", "house", "senate"],
        Field(description="Members of this chamber when they traded"),
    ] = "any"
    party: Annotated[
        Literal["any", "Democrat", "Republican", "Independent"],
        Field(description="Members of this party when they traded"),
    ] = "any"
    owners: Annotated[
        list[Owner],
        Field(description="Whose trades count: the member's own, a spouse's, joint, a child's"),
    ] = Field(default_factory=lambda: ["self", "spouse", "joint", "dependent"])
    asset_classes: Annotated[
        list[AssetClass],
        Field(description="Assets to copy; an option is bought as its underlying stock"),
    ] = Field(default_factory=lambda: ["stock", "etf", "option"])
    min_amount: Annotated[
        int,
        Field(ge=0, description="Only purchases whose amount range starts at least here"),
    ] = 0
    amount: Annotated[
        Literal["lower", "midpoint", "equal"],
        Field(
            description="With value sizing, weigh each purchase by its range's lower bound, its "
            "midpoint, or equally"
        ),
    ] = "midpoint"


@register
class CongressCopy(Strategy):
    name = "congress_copy"
    title = "Copy Congress purchases"
    description = (
        "Buys what members of Congress reported buying, at the first open after each report "
        "was filed, and holds it a fixed number of trading days. Choose members, or a chamber "
        "or party. Several purchases of one security in one report are one position. "
        "“On the trade date” buys the same purchases when they were made, which no copier "
        "could."
    )
    Params = CongressParams
    sources = (HOUSE_SOURCE, SENATE_SOURCE)
    as_held_label = "On the trade date"
    as_held_note = (
        "“On the trade date” buys each purchase at the first open on or after the day it was "
        "made, with no costs: no copier could, since a trade is public only once its report is "
        "filed (up to 45 days later), and the gap to the strategy is the cost of that delay."
    )

    def __init__(self) -> None:
        self._decisions: list[Decision] | None = None

    def decisions(self, ctx: DataContext, params: CongressParams) -> Iterable[Decision]:  # type: ignore[override]
        if self._decisions is None:
            if NOT_POINT_IN_TIME not in ctx.notes:
                ctx.notes.append(NOT_POINT_IN_TIME)
            self._decisions = sorted(
                self._compute(ctx, params), key=lambda d: (d.public_date, d.ref or "")
            )
        return self._decisions

    def as_held(self, ctx: DataContext, params: CongressParams) -> Iterable[Decision]:  # type: ignore[override]
        """The same purchases, entered from their trade date (``as_of``)."""
        return self.decisions(ctx, params)

    def _compute(self, ctx: DataContext, params: CongressParams) -> Iterable[Decision]:
        txn = CongressTxn
        stmt = (
            select(txn, Filing, CongressAssetMap, Politician)
            .join(Filing, Filing.id == txn.filing_id)
            .join(Politician, Politician.id == txn.politician_id)
            .outerjoin(CongressAssetMap, CongressAssetMap.asset_key == txn.asset_key)
            .where(
                *current_rows(),
                txn.txn_type == "purchase",
                txn.asset_class.in_(params.asset_classes),
                txn.owner.in_(params.owners),
                txn.amount_low >= params.min_amount,
                Filing.filed_date >= params.start,
                Filing.filed_date <= ctx.end,
                # Treasuries, bonds and private holdings aren't listed securities to buy.
                (CongressAssetMap.status.is_(None)) | (CongressAssetMap.status != "not_security"),
            )
        )
        if params.members:
            wanted = [m.strip().upper() for m in params.members if m.strip()]
            stmt = stmt.where(Politician.bioguide_id.in_(wanted))
        if params.chamber != "any" or params.party != "any":
            term = [
                PoliticianTerm.politician_id == txn.politician_id,
                PoliticianTerm.start <= txn.txn_date,
                PoliticianTerm.end >= txn.txn_date,
            ]
            if params.chamber != "any":
                term.append(PoliticianTerm.chamber == params.chamber)
            if params.party != "any":
                term.append(PoliticianTerm.party == params.party)
            stmt = stmt.where(exists().where(and_(*term)))

        # One position per report and security (or unmapped asset).
        groups: dict[tuple[int, str], list] = defaultdict(list)
        for row in ctx.session.execute(stmt).all():
            t, _, asset, _ = row
            mapped = asset is not None and asset.status == "mapped" and asset.security_id
            key = f"S:{asset.security_id}" if mapped else t.asset_key
            groups[(t.filing_id, key)].append(row)

        open_ended = False
        for rows in groups.values():
            t0, filing, asset, member = rows[0]
            mapped = asset is not None and asset.status == "mapped" and asset.security_id
            low = sum(t.amount_low for t, *_ in rows)
            high = (
                None
                if any(t.amount_high is None for t, *_ in rows)
                else sum(t.amount_high for t, *_ in rows)
            )
            open_ended = open_ended or high is None
            if params.amount == "equal":
                value = 1.0
            elif params.amount == "lower" or high is None:
                value = float(low)
            else:
                value = (low + high) / 2
            traded: date = min(t.txn_date for t, *_ in rows)
            who = member.bioguide_id or member.full_name
            yield Decision(
                public_date=filing.public_date,
                accepted_at=filing.accepted_at,
                kind="open",
                items=(
                    Item(
                        security_id=asset.security_id if mapped else None,
                        value=value,
                        label=(asset.ticker if mapped and asset.ticker else t0.asset_text[:60]),
                        skip=None if mapped else UNRESOLVED,
                    ),
                ),
                ref=f"{filing.source}:{filing.accession} {who}",
                as_of=traded,
            )
        if open_ended and params.amount != "equal" and OPEN_ENDED not in ctx.notes:
            ctx.notes.append(OPEN_ENDED)
