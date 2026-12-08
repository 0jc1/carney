"""Congress reports: review and override what reported assets are (ID-3, ID-4).

An override is applied at once and kept through later mapping runs; removing it resolves the
asset again from its ticker and name.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Path, Query
from pydantic import BaseModel

from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.cusips import Override
from carney.api.schemas import IssuerRef
from carney.archive import RawArchive
from carney.db.models import CongressAssetOverride
from carney.queries import congress as queries
from carney.sources.congress import securities
from carney.sources.sec.edgar import EASTERN

router = APIRouter(tags=["congress"])

_KEY = Annotated[str, Path(min_length=3, max_length=500, pattern=r"^[TN]:")]


class AssetMapping(BaseModel):
    #: "T:" and the stated ticker, or "N:" and the name as reported.
    asset_key: str
    #: pending | mapped | not_security | unresolved
    status: str
    #: stated_ticker | ticker_history | name | class | override
    method: str | None
    #: high | low
    confidence: str | None
    ticker: str | None
    issuer: IssuerRef | None
    #: Linked to a security with prices.
    linked: bool
    note: str | None
    #: As reported (the most common spelling), the ticker it states, and its class.
    asset_text: str | None
    stated_ticker: str | None
    asset_class: str | None
    #: Rows reporting it and their latest trade date.
    rows: int
    last_txn_date: date | None
    resolved_at: datetime | None
    override: Override | None

    @classmethod
    def of(cls, row: queries.AssetRow) -> AssetMapping:
        m, o = row.mapping, row.override
        return cls(
            asset_key=m.asset_key,
            status=m.status,
            method=m.method,
            confidence=m.confidence,
            ticker=m.ticker,
            issuer=IssuerRef.of(row.issuer) if row.issuer else None,
            linked=m.security_id is not None,
            note=m.note,
            asset_text=m.asset_text,
            stated_ticker=m.stated_ticker,
            asset_class=m.asset_class,
            rows=m.rows,
            last_txn_date=m.last_txn_date,
            resolved_at=m.resolved_at,
            override=Override.model_construct(
                ticker=o.ticker, issuer_cik=o.issuer_cik, no_security=o.no_security, note=o.note
            )
            if o
            else None,
        )


class AssetPage(BaseModel):
    items: list[AssetMapping]
    total: int


@router.get("/congress/assets", response_model=AssetPage)
def list_assets(
    db: DbSession,
    view: queries.AssetView = "review",
    status: Literal["pending", "mapped", "not_security", "unresolved"] | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AssetPage:
    """Assets named in Congress reports, the most reported first. ``view``: review (unresolved
    or low confidence, without an override), all, or overrides."""
    rows, total = queries.list_assets(db, view=view, status=status, q=q, offset=offset, limit=limit)
    return AssetPage(items=[AssetMapping.of(r) for r in rows], total=total)


def _found(db: DbSession, asset_key: str) -> AssetMapping:
    row = queries.get_asset(db, asset_key)
    if row is None:
        raise HTTPException(status_code=404, detail="No such asset in Congress reports")
    return AssetMapping.of(row)


def _remap(db: DbSession, settings, asset_key: str) -> None:
    archive = RawArchive(settings.general.data_dir / "raw")
    securities.map_with_archive(db, archive, datetime.now(EASTERN).date(), keys=[asset_key])


@router.get("/congress/assets/{asset_key:path}", response_model=AssetMapping)
def get_asset(db: DbSession, asset_key: _KEY) -> AssetMapping:
    return _found(db, asset_key)


@router.put("/congress/assets/{asset_key:path}/override", response_model=AssetMapping)
def put_asset_override(
    db: DbSession, settings: SettingsDep, asset_key: _KEY, body: Annotated[Override, Body()]
) -> AssetMapping:
    """Say what an asset is (ID-4): applied now, and kept through later mapping runs."""
    _found(db, asset_key)
    override = db.get(CongressAssetOverride, asset_key) or CongressAssetOverride(
        asset_key=asset_key
    )
    override.ticker = body.ticker
    override.issuer_cik = body.issuer_cik
    override.no_security = body.no_security
    override.note = body.note
    db.add(override)
    db.flush()
    _remap(db, settings, asset_key)
    db.commit()
    return _found(db, asset_key)


@router.delete("/congress/assets/{asset_key:path}/override", response_model=AssetMapping)
def delete_asset_override(db: DbSession, settings: SettingsDep, asset_key: _KEY) -> AssetMapping:
    """Remove an override: the asset is resolved again from its ticker and name."""
    override = db.get(CongressAssetOverride, asset_key)
    if override is None:
        raise HTTPException(status_code=404, detail="This asset has no override")
    db.delete(override)
    db.flush()
    _remap(db, settings, asset_key)
    db.commit()
    return _found(db, asset_key)
