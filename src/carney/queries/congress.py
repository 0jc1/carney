"""Congress reports: reported assets for review (ID-3, ID-4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from carney.db.models import CongressAssetMap, CongressAssetOverride, Issuer
from carney.db.models.congress import MAPPED_ASSET, UNRESOLVED

AssetView = Literal["review", "all", "overrides"]


@dataclass
class AssetRow:
    mapping: CongressAssetMap
    issuer: Issuer | None
    override: CongressAssetOverride | None


def needs_review():
    """Unresolved, or mapped only at low confidence."""
    return or_(
        CongressAssetMap.status == UNRESOLVED,
        and_(CongressAssetMap.status == MAPPED_ASSET, CongressAssetMap.confidence == "low"),
    )


def _filtered(stmt: Select, *, view: AssetView, status: str | None, q: str | None) -> Select:
    if view == "review":
        stmt = stmt.where(needs_review(), CongressAssetOverride.asset_key.is_(None))
    elif view == "overrides":
        stmt = stmt.where(CongressAssetOverride.asset_key.is_not(None))
    if status is not None:
        stmt = stmt.where(CongressAssetMap.status == status)
    if q:
        text_q = q.strip()
        stmt = stmt.where(
            or_(
                CongressAssetMap.ticker == text_q.upper(),
                CongressAssetMap.stated_ticker == text_q.upper(),
                CongressAssetMap.asset_text.ilike(f"%{text_q}%"),
            )
        )
    return stmt


def list_assets(
    session: Session,
    *,
    view: AssetView = "review",
    status: str | None = None,
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[AssetRow], int]:
    """A page of reported assets, the most reported first, and how many match in all."""
    base = (
        select(CongressAssetMap, Issuer, CongressAssetOverride)
        .outerjoin(Issuer, Issuer.id == CongressAssetMap.issuer_id)
        .outerjoin(
            CongressAssetOverride, CongressAssetOverride.asset_key == CongressAssetMap.asset_key
        )
    )
    stmt = _filtered(base, view=view, status=status, q=q).order_by(
        CongressAssetMap.rows.desc(), CongressAssetMap.asset_key
    )
    rows = session.execute(stmt.offset(offset).limit(limit)).all()
    total = (
        session.scalar(
            _filtered(
                select(func.count())
                .select_from(CongressAssetMap)
                .outerjoin(
                    CongressAssetOverride,
                    CongressAssetOverride.asset_key == CongressAssetMap.asset_key,
                ),
                view=view,
                status=status,
                q=q,
            )
        )
        or 0
    )
    return [AssetRow(m, i, o) for m, i, o in rows], total


def get_asset(session: Session, asset_key: str) -> AssetRow | None:
    row = session.execute(
        select(CongressAssetMap, Issuer, CongressAssetOverride)
        .outerjoin(Issuer, Issuer.id == CongressAssetMap.issuer_id)
        .outerjoin(
            CongressAssetOverride, CongressAssetOverride.asset_key == CongressAssetMap.asset_key
        )
        .where(CongressAssetMap.asset_key == asset_key)
    ).first()
    return AssetRow(*row) if row else None


def assets_to_review(session: Session) -> int:
    return (
        session.scalar(
            select(func.count())
            .select_from(CongressAssetMap)
            .outerjoin(
                CongressAssetOverride,
                CongressAssetOverride.asset_key == CongressAssetMap.asset_key,
            )
            .where(needs_review(), CongressAssetOverride.asset_key.is_(None))
        )
        or 0
    )
