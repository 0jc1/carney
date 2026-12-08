"""Review and override CUSIP mappings (ID-4).

An override is applied at once: the mapping changes, its priced security is relinked, and the
quarters holding the CUSIP are marked for rebuilding. Mapping runs never look an overridden CUSIP
up again; removing the override sends it back to the queue.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Path, Query
from pydantic import BaseModel, Field, model_validator

from carney.api.deps import DbSession, SettingsDep
from carney.api.schemas import IssuerRef
from carney.archive import RawArchive
from carney.db.models import CusipMap, CusipOverride
from carney.queries import cusips as queries
from carney.sources.identifiers import mapping
from carney.sources.prices.tickers import sec_symbol
from carney.sources.sec.edgar import EASTERN

router = APIRouter(tags=["cusips"])

_CUSIP = r"^[0-9A-Za-z*@#]{1,12}$"
_TICKER = re.compile(r"^[A-Z0-9]{1,8}([-.][A-Z0-9]{1,4})?$")


class Override(BaseModel):
    #: SEC style (BRK-B); BRK.B and BRK/B are accepted.
    ticker: str | None = None
    #: The company's CIK, when the ticker doesn't say (or there is none).
    issuer_cik: str | None = None
    #: Not a listed security: leave it without a ticker.
    no_security: bool = False
    note: Annotated[str | None, Field(max_length=500)] = None

    @model_validator(mode="after")
    def _check(self) -> Override:
        if self.ticker:
            self.ticker = sec_symbol(self.ticker)
            if not _TICKER.match(self.ticker):
                raise ValueError(f"{self.ticker!r} is not a ticker")
        else:
            self.ticker = None
        if self.issuer_cik:
            digits = self.issuer_cik.strip()
            if not digits.isdigit() or len(digits) > 10:
                raise ValueError("issuer_cik must be up to 10 digits")
            self.issuer_cik = digits.zfill(10)
        else:
            self.issuer_cik = None
        if self.no_security and (self.ticker or self.issuer_cik):
            raise ValueError("no_security takes no ticker or CIK")
        if not self.no_security and not (self.ticker or self.issuer_cik):
            raise ValueError("give a ticker, a CIK, or no_security")
        return self


class CusipMapping(BaseModel):
    cusip: str
    #: pending | mapped | unlisted | not_found | invalid
    status: str
    ticker: str | None
    issuer: IssuerRef | None
    #: Linked to a security with prices.
    linked: bool
    #: openfigi | name | manual
    source: str | None
    #: high | low
    confidence: str | None
    note: str | None
    #: OpenFIGI's view: exchange code, security type, market sector, name.
    exchange: str | None
    security_type: str | None
    market_sector: str | None
    figi: str | None
    figi_name: str | None
    #: What 13F filers call it (latest quarter) and what SEC's 13(f) list calls it.
    name: str | None
    title_of_class: str | None
    list_name: str | None
    list_class: str | None
    #: Quarters held (period of report).
    first_quarter: date | None
    last_quarter: date | None
    #: Long value held in ``last_quarter`` (dollars), and by how many managers.
    value: int | None
    holders: int | None
    attempts: int
    attempted_at: datetime | None
    override: Override | None

    @classmethod
    def of(cls, row: queries.CusipRow) -> CusipMapping:
        m = row.mapping
        o = row.override
        return cls(
            cusip=m.cusip,
            status=m.status,
            ticker=m.ticker,
            issuer=IssuerRef.of(row.issuer) if row.issuer else None,
            linked=m.security_id is not None,
            source=m.source,
            confidence=m.confidence,
            note=m.note,
            exchange=m.exchange,
            security_type=m.security_type,
            market_sector=m.market_sector,
            figi=m.figi,
            figi_name=m.figi_name,
            name=m.name,
            title_of_class=m.title_of_class,
            list_name=m.list_name,
            list_class=m.list_class,
            first_quarter=m.first_quarter,
            last_quarter=m.last_quarter,
            value=m.value,
            holders=m.holders,
            attempts=m.attempts,
            attempted_at=m.attempted_at,
            override=Override.model_construct(
                ticker=o.ticker, issuer_cik=o.issuer_cik, no_security=o.no_security, note=o.note
            )
            if o
            else None,
        )


class CusipPage(BaseModel):
    items: list[CusipMapping]
    total: int


@router.get("/cusips", response_model=CusipPage)
def list_cusips(
    db: DbSession,
    view: queries.View = "review",
    status: Literal["pending", "mapped", "unlisted", "not_found", "invalid"] | None = None,
    confidence: Literal["high", "low"] | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: queries.Sort = "value",
    order: Literal["asc", "desc"] = "desc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CusipPage:
    """CUSIP mappings, most valuable first. ``view``: review (not found, invalid, low confidence
    and delisted, without an override), all, or overrides."""
    rows, total = queries.list_cusips(
        db,
        view=view,
        status=status,
        confidence=confidence,
        q=q,
        sort=sort,
        order=order,
        offset=offset,
        limit=limit,
    )
    return CusipPage(items=[CusipMapping.of(r) for r in rows], total=total)


def _found(db: DbSession, cusip: str) -> CusipMapping:
    row = queries.get_cusip(db, cusip)
    if row is None:
        raise HTTPException(status_code=404, detail="No such CUSIP in 13F filings")
    return CusipMapping.of(row)


@router.get("/cusips/{cusip}", response_model=CusipMapping)
def get_cusip(db: DbSession, cusip: Annotated[str, Path(pattern=_CUSIP)]) -> CusipMapping:
    return _found(db, cusip.upper())


@router.put("/cusips/{cusip}/override", response_model=CusipMapping)
def put_override(
    db: DbSession,
    settings: SettingsDep,
    cusip: Annotated[str, Path(pattern=_CUSIP)],
    body: Annotated[Override, Body()],
) -> CusipMapping:
    """Map a CUSIP by hand (ID-4); applied now, and kept through later mapping runs."""
    cusip = cusip.upper()
    _found(db, cusip)
    override = db.get(CusipOverride, cusip) or CusipOverride(cusip=cusip)
    override.ticker = body.ticker
    override.issuer_cik = body.issuer_cik
    override.no_security = body.no_security
    override.note = body.note
    db.add(override)
    db.flush()
    archive = RawArchive(settings.general.data_dir / "raw")
    directory = mapping.Directory.load(
        db, mapping.archived_listing(db, archive), datetime.now(EASTERN).date()
    )
    # The override's row may already say the same thing; write it again regardless.
    db.get(CusipMap, cusip).source = None
    changed = mapping.apply_overrides(db, directory, [cusip])
    changed |= mapping.link_securities(db)
    mapping.mark_cusips_dirty(db, changed | {cusip})
    db.commit()
    return _found(db, cusip)


@router.delete("/cusips/{cusip}/override", response_model=CusipMapping)
def delete_override(db: DbSession, cusip: Annotated[str, Path(pattern=_CUSIP)]) -> CusipMapping:
    """Remove an override: the CUSIP is looked up again on the next mapping run."""
    cusip = cusip.upper()
    override = db.get(CusipOverride, cusip)
    if override is None:
        raise HTTPException(status_code=404, detail="This CUSIP has no override")
    db.delete(override)
    mapping.release(db, cusip)
    mapping.mark_cusips_dirty(db, {cusip})
    db.commit()
    return _found(db, cusip)
