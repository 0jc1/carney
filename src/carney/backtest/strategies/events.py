"""The event-filter template (BT-2g): buy after the insider events a feed filter matches (AN-5)."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from carney.analytics.events import find_events
from carney.backtest.interface import (
    UNRESOLVED,
    DataContext,
    Decision,
    EventParams,
    Item,
    Strategy,
    register,
)
from carney.queries.feed import FeedFilter
from carney.queries.prices import default_securities
from carney.sources.sec.ownership.ingest import SOURCE as INSIDER_SOURCE

TradeType = Literal[
    "open_market_buy",
    "open_market_sell",
    "grant_award",
    "option_exercise",
    "tax_withholding",
    "gift",
    "conversion",
    "other",
]
Role = Literal["director", "officer", "ten_percent_owner", "other"]


class EventFilterParams(EventParams):
    """The feed's filters (named as in the feed's address), and how positions are held."""

    trade_type: Annotated[
        list[TradeType], Field(description="Trade types (any of them)", min_length=1)
    ] = ["open_market_buy"]  # noqa: RUF012 (pydantic copies defaults)
    role: Annotated[
        list[Role], Field(description="Any reporting owner has one of these roles (none: any)")
    ] = []  # noqa: RUF012
    form: Annotated[
        list[Literal["3", "4", "5"]],
        Field(description="Base form types, amendments included (none: all)"),
    ] = []  # noqa: RUF012
    min_value: Annotated[
        float | None, Field(ge=0, description="Only trades of at least this many dollars")
    ] = None
    exclude_planned: Annotated[
        bool, Field(description="Leave out trades under Rule 10b5-1 plans")
    ] = True
    derivative: Annotated[
        bool | None,
        Field(description="false: share trades only; true: derivative trades only; none: both"),
    ] = False


@register
class EventFilter(Strategy):
    name = "event_filter"
    title = "Insider event filter"
    description = (
        "Buys a company at the first open after each filing with trades matching the filters "
        "(as on the insider feed) becomes public, and holds it a fixed number of trading days. "
        "One filing's matching trades are one event. Priced by the company's main share class."
    )
    Params = EventFilterParams
    sources = (INSIDER_SOURCE,)

    def decisions(self, ctx: DataContext, params: EventFilterParams) -> Iterable[Decision]:  # type: ignore[override]
        flt = FeedFilter(
            forms=params.form,
            trade_types=params.trade_type,
            roles=params.role,
            min_value=Decimal(str(params.min_value)) if params.min_value is not None else None,
            since=ctx.start,
            until=ctx.end,
            exclude_planned=params.exclude_planned,
            derivative=params.derivative,
        )
        events, _ = find_events(ctx.session, flt, limit=None)
        securities = default_securities(ctx.session, {e.issuer_id for e in events})
        for e in events:
            priced = securities.get(e.issuer_id)
            yield Decision(
                public_date=e.public_date,
                accepted_at=e.accepted_at,
                kind="open",
                items=(
                    Item(
                        security_id=priced.security.id if priced else None,
                        value=e.value,
                        label=priced.security.ticker if priced else None,
                        skip=None if priced else UNRESOLVED,
                    ),
                ),
                ref=e.accession,
            )
