"""CUSIP mappings for review (ID-4): the unresolved and the doubtful, most valuable first."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from carney.db.models import CusipMap, CusipOverride, Issuer
from carney.db.models.identifiers import INVALID, NOT_FOUND, UNLISTED

View = Literal["review", "all", "overrides"]
Sort = Literal["value", "holders", "last_quarter", "cusip"]


@dataclass
class CusipRow:
    mapping: CusipMap
    issuer: Issuer | None
    override: CusipOverride | None


def _needs_review():
    """Not found, invalid, low confidence, or unlisted by OpenFIGI's say-so alone."""
    return or_(
        CusipMap.status.in_([NOT_FOUND, INVALID]),
        CusipMap.confidence == "low",
        and_(CusipMap.status == UNLISTED, CusipMap.note == "delisted"),
    )


def _filtered(
    stmt: Select, *, view: View, status: str | None, confidence: str | None, q: str | None
) -> Select:
    if view == "review":
        stmt = stmt.where(_needs_review(), CusipOverride.cusip.is_(None))
    elif view == "overrides":
        stmt = stmt.where(CusipOverride.cusip.is_not(None))
    if status is not None:
        stmt = stmt.where(CusipMap.status == status)
    if confidence is not None:
        stmt = stmt.where(CusipMap.confidence == confidence)
    if q:
        text_q = q.strip()
        pattern = f"%{text_q}%"
        stmt = stmt.where(
            or_(
                CusipMap.cusip.startswith(text_q.upper()),
                CusipMap.ticker == text_q.upper(),
                CusipMap.name.ilike(pattern),
                CusipMap.list_name.ilike(pattern),
                CusipMap.figi_name.ilike(pattern),
            )
        )
    return stmt


def list_cusips(
    session: Session,
    *,
    view: View = "review",
    status: str | None = None,
    confidence: str | None = None,
    q: str | None = None,
    sort: Sort = "value",
    order: Literal["asc", "desc"] = "desc",
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[CusipRow], int]:
    """A page of mappings and how many match in all."""
    base = select(CusipMap, Issuer, CusipOverride).outerjoin(
        Issuer, Issuer.id == CusipMap.issuer_id
    )
    base = base.outerjoin(CusipOverride, CusipOverride.cusip == CusipMap.cusip)
    stmt = _filtered(base, view=view, status=status, confidence=confidence, q=q)
    column = {
        "value": CusipMap.value,
        "holders": CusipMap.holders,
        "last_quarter": CusipMap.last_quarter,
        "cusip": CusipMap.cusip,
    }[sort]
    ordered = column.desc().nulls_last() if order == "desc" else column.asc().nulls_last()
    rows = session.execute(stmt.order_by(ordered, CusipMap.cusip).offset(offset).limit(limit)).all()
    total_stmt = _filtered(
        select(func.count())
        .select_from(CusipMap)
        .outerjoin(CusipOverride, CusipOverride.cusip == CusipMap.cusip),
        view=view,
        status=status,
        confidence=confidence,
        q=q,
    )
    total = session.scalar(total_stmt) or 0
    return [CusipRow(m, i, o) for m, i, o in rows], total


def get_cusip(session: Session, cusip: str) -> CusipRow | None:
    row = session.execute(
        select(CusipMap, Issuer, CusipOverride)
        .outerjoin(Issuer, Issuer.id == CusipMap.issuer_id)
        .outerjoin(CusipOverride, CusipOverride.cusip == CusipMap.cusip)
        .where(CusipMap.cusip == cusip)
    ).first()
    return CusipRow(*row) if row else None
