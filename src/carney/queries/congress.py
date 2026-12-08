"""Congress reports: documents and their rows (CG-4, CG-6), and reported assets for review
(ID-3, ID-4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from carney.db.models import (
    CongressAssetMap,
    CongressAssetOverride,
    CongressDocument,
    CongressTxn,
    Filing,
    Issuer,
    Politician,
)
from carney.db.models.congress import FAILED, MANUAL, MAPPED_ASSET, UNPARSED, UNRESOLVED
from carney.sources.congress.loader import current_rows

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


# --- documents --------------------------------------------------------------------------------

DocumentView = Literal["open", "unparsed", "failed", "all"]


@dataclass
class DocumentRow:
    filing: Filing
    document: CongressDocument
    politician: Politician
    #: Rows entered by hand.
    manual_rows: int


def _manual_count():
    return (
        select(func.count())
        .where(CongressTxn.filing_id == CongressDocument.filing_id, CongressTxn.method == MANUAL)
        .correlate(CongressDocument)
        .scalar_subquery()
    )


def _documents(stmt: Select, *, view: DocumentView, q: str | None) -> Select:
    if view == "open":
        stmt = stmt.where(
            CongressDocument.parse_status.in_([UNPARSED, FAILED]), _manual_count() == 0
        )
    elif view != "all":
        stmt = stmt.where(CongressDocument.parse_status == view)
    if q:
        text_q = q.strip()
        stmt = stmt.where(
            or_(
                Filing.accession == text_q,
                CongressDocument.filer_name.ilike(f"%{text_q}%"),
                Politician.full_name.ilike(f"%{text_q}%"),
            )
        )
    return stmt


def list_documents(
    session: Session,
    *,
    view: DocumentView = "open",
    q: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[DocumentRow], int]:
    """Reports, the latest filed first. ``open``: unparsed or failed, with no rows entered by
    hand yet (CG-4)."""
    base = (
        select(Filing, CongressDocument, Politician)
        .join(CongressDocument, CongressDocument.filing_id == Filing.id)
        .join(Politician, Politician.id == CongressDocument.politician_id)
    )
    stmt = _documents(base.add_columns(_manual_count()), view=view, q=q)
    rows = session.execute(
        stmt.order_by(Filing.filed_date.desc(), Filing.accession.desc()).offset(offset).limit(limit)
    ).all()
    total = (
        session.scalar(
            _documents(
                select(func.count())
                .select_from(Filing)
                .join(CongressDocument, CongressDocument.filing_id == Filing.id)
                .join(Politician, Politician.id == CongressDocument.politician_id),
                view=view,
                q=q,
            )
        )
        or 0
    )
    return [DocumentRow(f, d, p, n) for f, d, p, n in rows], total


def open_documents(session: Session, source: str) -> int:
    """Unparsed or failed reports with no rows entered by hand."""
    return (
        session.scalar(
            _documents(
                select(func.count())
                .select_from(Filing)
                .join(CongressDocument, CongressDocument.filing_id == Filing.id)
                .join(Politician, Politician.id == CongressDocument.politician_id)
                .where(Filing.source == source),
                view="open",
                q=None,
            )
        )
        or 0
    )


def get_document(session: Session, source: str, accession: str) -> DocumentRow | None:
    row = session.execute(
        select(Filing, CongressDocument, Politician, _manual_count())
        .join(CongressDocument, CongressDocument.filing_id == Filing.id)
        .join(Politician, Politician.id == CongressDocument.politician_id)
        .where(Filing.source == source, Filing.accession == accession)
    ).first()
    return DocumentRow(*row) if row else None


@dataclass
class TxnView:
    txn: CongressTxn
    asset: CongressAssetMap | None
    issuer: Issuer | None
    #: As it stands: not superseded, hidden or corrected.
    current: bool


def document_rows(session: Session, filing_id: int) -> list[TxnView]:
    """Every row of a report: read from the document and entered by hand, in order."""
    current = and_(*current_rows()).label("current")
    rows = session.execute(
        select(CongressTxn, CongressAssetMap, Issuer, current)
        .outerjoin(CongressAssetMap, CongressAssetMap.asset_key == CongressTxn.asset_key)
        .outerjoin(Issuer, Issuer.id == CongressAssetMap.issuer_id)
        .where(CongressTxn.filing_id == filing_id)
        .order_by(CongressTxn.method.desc(), CongressTxn.row_no)
    ).all()
    return [TxnView(t, a, i, bool(c)) for t, a, i, c in rows]
