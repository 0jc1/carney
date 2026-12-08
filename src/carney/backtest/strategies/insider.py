"""Insider templates (BT-2a): follow insider clusters (AN-1)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated

from pydantic import Field
from sqlalchemy import select

from carney.analytics.clusters import Rule, clusters
from carney.backtest.interface import (
    UNRESOLVED,
    DataContext,
    Decision,
    EventParams,
    Item,
    Strategy,
    register,
)
from carney.db.models import Issuer
from carney.queries.prices import default_securities
from carney.sources.sec.ownership.ingest import SOURCE as INSIDER_SOURCE


class ClusterParams(EventParams):
    min_insiders: Annotated[
        int, Field(ge=1, le=50, description="Distinct insiders buying in the window")
    ] = 3
    min_value: Annotated[
        float, Field(ge=0, description="Dollars they bought together in the window")
    ] = 250_000
    window_days: Annotated[
        int, Field(ge=1, le=365, description="Window, in days by public date")
    ] = 30
    ceo_cfo_value: Annotated[
        float,
        Field(ge=0, description="Or one CEO or CFO buying at least this much (0: off)"),
    ] = 100_000
    include_planned: Annotated[bool, Field(description="Count trades under Rule 10b5-1 plans")] = (
        False
    )
    include_ten_percent: Annotated[
        bool, Field(description="Count owners who are only 10% holders")
    ] = False


@register
class InsiderCluster(Strategy):
    name = "insider_cluster"
    title = "Insider cluster follow"
    description = (
        "Buys a company at the first open after an insider cluster becomes public: several "
        "insiders buying in the open market within a window, or the CEO or CFO buying a lot. "
        "Holds each position a fixed number of trading days. Priced by the company's main "
        "share class."
    )
    Params = ClusterParams
    sources = (INSIDER_SOURCE,)

    def decisions(self, ctx: DataContext, params: ClusterParams) -> Iterable[Decision]:  # type: ignore[override]
        rule = Rule(
            min_insiders=params.min_insiders,
            min_value=params.min_value,
            window_days=params.window_days,
            ceo_cfo_value=params.ceo_cfo_value,
            include_planned=params.include_planned,
            include_ten_percent=params.include_ten_percent,
        )
        found = clusters(ctx.session, ctx.start, ctx.end, rule)
        issuer_ids = {c.issuer_id for c in found}
        securities = default_securities(ctx.session, issuer_ids)
        issuers = {
            i.id: i for i in ctx.session.scalars(select(Issuer).where(Issuer.id.in_(issuer_ids)))
        }
        for c in found:
            priced = securities.get(c.issuer_id)
            issuer = issuers.get(c.issuer_id)
            label = (
                priced.security.ticker
                if priced
                else (issuer.ticker or issuer.name if issuer else None)
            )
            yield Decision(
                public_date=c.public_date,
                accepted_at=c.accepted_at,
                kind="open",
                items=(
                    Item(
                        security_id=priced.security.id if priced else None,
                        value=c.value,
                        label=label,
                        skip=None if priced else UNRESOLVED,
                    ),
                ),
                # The completing filing first.
                ref=" ".join([c.completing.accession] + [e.accession for e in c.events[:-1]]),
            )
