"""Congress reports: documents and rows entered by hand (CG-4, CG-6), and what reported assets
are (ID-3, ID-4).

Rows entered by hand are kept when the report is parsed again. An asset override is applied at
once and kept through later mapping runs; removing it resolves the asset again from its ticker
and name.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Path, Query
from pydantic import BaseModel, Field

from carney.api.deps import DbSession, SettingsDep
from carney.api.routers.cusips import Override
from carney.api.schemas import IssuerRef, PoliticianRef
from carney.archive import RawArchive
from carney.db.models import CongressAssetOverride, CongressTxn
from carney.queries import congress as queries
from carney.sources.congress import manual, securities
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
    _remap_keys(db, settings, {asset_key})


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


# --- documents and their rows (CG-4, CG-6) ----------------------------------------------------

Source = Literal["house", "senate"]
_DOC = Annotated[str, Path(pattern=r"^[0-9A-Za-z-]{1,64}$")]


class CongressDocumentInfo(BaseModel):
    source: str
    #: The House DocID or Senate report ID.
    doc_id: str
    politician: PoliticianRef
    #: The filer as the report names them.
    filer_name: str
    state_dst: str | None
    filed_date: date
    #: The original on the chamber's site.
    url: str | None
    #: electronic | paper
    kind: str
    #: parsed | unparsed (a scan) | failed (unreadable)
    parse_status: str
    unparsed_reason: str | None
    pages: int | None
    #: Rows read from the document, and entered by hand.
    txn_count: int
    manual_rows: int

    @classmethod
    def of(cls, row: queries.DocumentRow) -> CongressDocumentInfo:
        f, d = row.filing, row.document
        return cls(
            source=f.source,
            doc_id=f.accession,
            politician=PoliticianRef.of(row.politician),
            filer_name=d.filer_name,
            state_dst=d.state_dst,
            filed_date=f.filed_date,
            url=f.url,
            kind=d.kind,
            parse_status=d.parse_status,
            unparsed_reason=d.unparsed_reason,
            pages=d.pages,
            txn_count=d.txn_count,
            manual_rows=row.manual_rows,
        )


class DocumentPage(BaseModel):
    items: list[CongressDocumentInfo]
    total: int


class CongressRow(BaseModel):
    id: int
    row_no: int
    #: text (read from the document) | manual (entered by hand)
    method: str
    #: A manual row standing in for this parsed row.
    corrects_row_no: int | None
    hidden: bool
    #: The later amending row that restates this one.
    superseded_by_id: int | None
    #: As it stands: not superseded, hidden or corrected.
    current: bool
    #: self | spouse | joint | dependent
    owner: str
    asset_text: str
    stated_ticker: str | None
    asset_class: str
    asset_key: str
    #: What the asset maps to (S-31).
    ticker: str | None
    issuer: IssuerRef | None
    #: purchase | sale | partial_sale | exchange
    txn_type: str
    txn_date: date
    notification_date: date | None
    #: A range: high is None for "Over $X" (CG-3).
    amount_low: int
    amount_high: int | None
    amount_text: str
    filing_status: str | None
    subholding_of: str | None
    location: str | None
    description: str | None
    comment: str | None
    lag_days: int
    late: bool
    flags: list[str]

    @classmethod
    def of(cls, view: queries.TxnView) -> CongressRow:
        t, a = view.txn, view.asset
        return cls(
            id=t.id,
            row_no=t.row_no,
            method=t.method,
            corrects_row_no=t.corrects_row_no,
            hidden=t.hidden,
            superseded_by_id=t.superseded_by_id,
            current=view.current,
            owner=t.owner,
            asset_text=t.asset_text,
            stated_ticker=t.stated_ticker,
            asset_class=t.asset_class,
            asset_key=t.asset_key,
            ticker=a.ticker if a is not None and a.status == "mapped" else None,
            issuer=IssuerRef.of(view.issuer) if view.issuer else None,
            txn_type=t.txn_type,
            txn_date=t.txn_date,
            notification_date=t.notification_date,
            amount_low=t.amount_low,
            amount_high=t.amount_high,
            amount_text=t.amount_text,
            filing_status=t.filing_status,
            subholding_of=t.subholding_of,
            location=t.location,
            description=t.description,
            comment=t.comment,
            lag_days=t.lag_days,
            late=t.late,
            flags=list(t.flags or []),
        )


class CongressDocumentDetail(CongressDocumentInfo):
    rows: list[CongressRow]


class RowBody(BaseModel):
    """A row entered by hand (CG-6)."""

    owner: Literal["self", "spouse", "joint", "dependent"]
    asset_text: Annotated[str, Field(min_length=1, max_length=300)]
    #: The ticker, when the report states one.
    ticker: Annotated[str | None, Field(max_length=16)] = None
    asset_class: Literal["stock", "etf", "option", "fund", "bond", "government", "crypto", "other"]
    txn_type: Literal["purchase", "sale", "partial_sale", "exchange"]
    txn_date: date
    notification_date: date | None = None
    #: As the report gives it: "$1,001 - $15,000", "Over $50,000,000".
    amount: Annotated[str, Field(min_length=1, max_length=100)]
    filing_status: Literal["new", "amended"] = "new"
    description: Annotated[str | None, Field(max_length=2000)] = None
    comment: Annotated[str | None, Field(max_length=2000)] = None
    #: The parsed row this one corrects: it stands in for that row.
    corrects_row_no: Annotated[int | None, Field(ge=1)] = None


class HiddenBody(BaseModel):
    hidden: bool


@router.get("/congress/documents", response_model=DocumentPage)
def list_documents(
    db: DbSession,
    view: queries.DocumentView = "open",
    q: Annotated[str | None, Query(max_length=100)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DocumentPage:
    """Congress reports, the latest filed first. ``open``: unparsed or failed, with no rows
    entered by hand yet (CG-4)."""
    rows, total = queries.list_documents(db, view=view, q=q, offset=offset, limit=limit)
    return DocumentPage(items=[CongressDocumentInfo.of(r) for r in rows], total=total)


def _document(db: DbSession, source: str, doc_id: str) -> queries.DocumentRow:
    row = queries.get_document(db, source, doc_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such Congress report")
    return row


def _detail(db: DbSession, source: str, doc_id: str) -> CongressDocumentDetail:
    row = _document(db, source, doc_id)
    info = CongressDocumentInfo.of(row)
    rows = [CongressRow.of(v) for v in queries.document_rows(db, row.filing.id)]
    return CongressDocumentDetail(**info.model_dump(), rows=rows)


@router.get("/congress/documents/{source}/{doc_id}", response_model=CongressDocumentDetail)
def get_document(db: DbSession, source: Source, doc_id: _DOC) -> CongressDocumentDetail:
    """A report with every row: read from the document and entered by hand."""
    return _detail(db, source, doc_id)


def _row_of(db: DbSession, filing_id: int, row_id: int) -> CongressTxn:
    row = db.get(CongressTxn, row_id)
    if row is None or row.filing_id != filing_id:
        raise HTTPException(status_code=404, detail="No such row in this report")
    return row


def _input(body: RowBody) -> manual.RowInput:
    return manual.RowInput(**body.model_dump())


def _unprocessable(exc: manual.ManualRowError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail=[{"loc": ["body", exc.field], "msg": str(exc), "type": "value_error"}],
    )


def _after_change(db: DbSession, settings, asset_keys: set[str]) -> None:
    securities.collect(db)
    _remap_keys(db, settings, asset_keys)
    db.commit()


def _remap_keys(db: DbSession, settings, keys: set[str]) -> None:
    archive = RawArchive(settings.general.data_dir / "raw")
    securities.map_with_archive(db, archive, datetime.now(EASTERN).date(), keys=sorted(keys))


@router.post(
    "/congress/documents/{source}/{doc_id}/rows",
    response_model=CongressDocumentDetail,
    status_code=201,
)
def add_row(
    db: DbSession, settings: SettingsDep, source: Source, doc_id: _DOC, body: RowBody
) -> CongressDocumentDetail:
    """Enter a row by hand (a scanned report's, or a correction of a parsed row)."""
    found = _document(db, source, doc_id)
    try:
        row = manual.add_row(
            db, found.document, _input(body), late_days=settings.congress.late_days
        )
    except manual.ManualRowError as exc:
        raise _unprocessable(exc) from exc
    _after_change(db, settings, {row.asset_key})
    return _detail(db, source, doc_id)


@router.put(
    "/congress/documents/{source}/{doc_id}/rows/{row_id}", response_model=CongressDocumentDetail
)
def update_row(
    db: DbSession,
    settings: SettingsDep,
    source: Source,
    doc_id: _DOC,
    row_id: int,
    body: RowBody,
) -> CongressDocumentDetail:
    """Change a row entered by hand."""
    found = _document(db, source, doc_id)
    row = _row_of(db, found.filing.id, row_id)
    before = row.asset_key
    try:
        manual.update_row(db, row, _input(body), late_days=settings.congress.late_days)
    except manual.ManualRowError as exc:
        raise _unprocessable(exc) from exc
    _after_change(db, settings, {before, row.asset_key})
    return _detail(db, source, doc_id)


@router.delete(
    "/congress/documents/{source}/{doc_id}/rows/{row_id}", response_model=CongressDocumentDetail
)
def delete_row(
    db: DbSession, settings: SettingsDep, source: Source, doc_id: _DOC, row_id: int
) -> CongressDocumentDetail:
    """Delete a row entered by hand (rows read from the document are hidden instead)."""
    found = _document(db, source, doc_id)
    row = _row_of(db, found.filing.id, row_id)
    key = row.asset_key
    try:
        manual.delete_row(db, row)
    except manual.ManualRowError as exc:
        raise _unprocessable(exc) from exc
    _after_change(db, settings, {key})
    return _detail(db, source, doc_id)


@router.put(
    "/congress/documents/{source}/{doc_id}/rows/{row_id}/hidden",
    response_model=CongressDocumentDetail,
)
def hide_row(
    db: DbSession, source: Source, doc_id: _DOC, row_id: int, body: HiddenBody
) -> CongressDocumentDetail:
    """Hide a row (wrong, or a duplicate), or show it again."""
    found = _document(db, source, doc_id)
    manual.set_hidden(db, _row_of(db, found.filing.id, row_id), body.hidden)
    db.commit()
    return _detail(db, source, doc_id)
