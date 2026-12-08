"""Screeners (UI-7). The 13F consensus screener (AN-3): which securities managers held, bought,
sold and newly opened most in a quarter, read from the rebuilt ``security_quarter_13f``."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from carney.api.deps import DbSession
from carney.queries import consensus
from carney.queries.consensus import View
from carney.sources.sec.edgar import EASTERN
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.model import quarter_end

router = APIRouter(tags=["screeners"])


class Completeness(BaseModel):
    """How many of the quarter's reports are in. 13F reports are due 45 days after the quarter's
    end, so a recent quarter's numbers move as filings arrive."""

    deadline: date
    days_since_end: int
    past_deadline: bool
    #: Managers with a report for the quarter, and for the quarter before.
    managers: int
    previous_managers: int
    #: The latest quarter past its deadline with reports in numbers (the default).
    latest_complete: date | None


class ConsensusRow(BaseModel):
    """A security in the quarter, by kind. Holder counts are managers; ``bought`` and ``sold``
    are dollars traded by managers that filed both quarters, at each one's implied price
    (a sale capped at the position's value the quarter before)."""

    #: ``T:<ticker>`` for CUSIPs linked to a priced security, else ``C:<cusip>``.
    position_key: str
    kind: str
    cusip: str | None
    ticker: str | None
    name: str | None
    issuer_cik: str | None
    holders: int
    prev_holders: int
    new_holders: int
    added: int
    reduced: int
    unchanged: int
    sold_out: int
    first_report: int
    shares: float
    #: The quarter before, adjusted for splits by ``split_factor``.
    prev_shares: float
    value: float
    prev_value: float
    bought: float
    sold: float
    net: float
    split_factor: float
    flags: list[str]

    @classmethod
    def of(cls, row: dict[str, Any]) -> ConsensusRow:
        return cls(**row, net=row["bought"] - row["sold"])


class ConsensusPage(BaseModel):
    quarter: date
    previous: date
    view: View
    kind: str
    completeness: Completeness
    #: Quarters with summaries, newest first.
    quarters: list[date]
    total: int
    items: list[ConsensusRow]


def _today() -> date:
    return datetime.now(EASTERN).date()


def _chosen(db: DbSession, quarter: date | None) -> date:
    if quarter is not None:
        return quarter_end(quarter)
    found = consensus.default_quarter(db, _today())
    if found is None:
        raise HTTPException(status_code=404, detail="No 13F quarters are summarized yet")
    return found


KindQuery = Annotated[
    str, Query(pattern="^(SH|PRN|CALL|PUT)$", description="SH | PRN | CALL | PUT")
]
QuarterQuery = Annotated[
    date | None, Query(description="Any day of the quarter (default: the latest complete one)")
]
MinHolders = Annotated[
    int,
    Query(ge=1, le=10_000, description="Fewest holders (for the new view: new holders)"),
]


@router.get("/screeners/13f", response_model=ConsensusPage)
def consensus_screener(
    db: DbSession,
    quarter: QuarterQuery = None,
    view: View = View.held,
    kind: KindQuery = "SH",
    min_holders: MinHolders = 1,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> ConsensusPage:
    """Securities by how many managers held them (held), net dollars bought (bought) or sold
    (sold), or how many opened a new position (new)."""
    chosen = _chosen(db, quarter)
    rows, total = consensus.screen(
        db, chosen, view, kind=kind, min_holders=min_holders, offset=offset, limit=limit
    )
    found = consensus.completeness(db, chosen, _today())
    return ConsensusPage(
        quarter=chosen,
        previous=derive.previous_quarter(chosen),
        view=view,
        kind=kind,
        completeness=Completeness(
            deadline=found.deadline,
            days_since_end=found.days_since_end,
            past_deadline=found.past_deadline,
            managers=found.managers,
            previous_managers=found.previous_managers,
            latest_complete=found.latest_complete,
        ),
        quarters=consensus.quarters(db),
        total=total,
        items=[ConsensusRow.of(r) for r in rows],
    )


_CSV_COLUMNS = [
    "quarter",
    "ticker",
    "name",
    "cusip",
    "kind",
    "holders",
    "prev_holders",
    "new_holders",
    "added",
    "reduced",
    "unchanged",
    "sold_out",
    "first_report",
    "shares",
    "prev_shares_split_adjusted",
    "value_usd",
    "prev_value_usd",
    "bought_usd",
    "sold_usd",
    "net_usd",
    "split_factor",
    "flags",
    "issuer_cik",
]


@router.get(
    "/screeners/13f.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV file"}},
)
def consensus_screener_csv(
    db: DbSession,
    quarter: QuarterQuery = None,
    view: View = View.held,
    kind: KindQuery = "SH",
    min_holders: MinHolders = 1,
) -> StreamingResponse:
    """Every matching security (up to 100,000) as CSV."""
    chosen = _chosen(db, quarter)
    rows, _ = consensus.screen(
        db, chosen, view, kind=kind, min_holders=min_holders, limit=consensus.CSV_LIMIT
    )

    def lines() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(_CSV_COLUMNS)
        for r in rows:
            writer.writerow(
                [
                    chosen.isoformat(),
                    r["ticker"],
                    r["name"],
                    r["cusip"],
                    r["kind"],
                    r["holders"],
                    r["prev_holders"],
                    r["new_holders"],
                    r["added"],
                    r["reduced"],
                    r["unchanged"],
                    r["sold_out"],
                    r["first_report"],
                    r["shares"],
                    r["prev_shares"],
                    round(r["value"], 2),
                    round(r["prev_value"], 2),
                    round(r["bought"], 2),
                    round(r["sold"], 2),
                    round(r["bought"] - r["sold"], 2),
                    r["split_factor"],
                    " ".join(r["flags"] or []),
                    r["issuer_cik"],
                ]
            )
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()

    name = f"carney-13f-{view.value}-{kind}-{chosen.isoformat()}.csv"
    return StreamingResponse(
        lines(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
