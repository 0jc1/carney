"""Resume cursors (``source_state``, NF-R1) and per-document failures (``parse_error``, ING-7)."""

from __future__ import annotations

import traceback
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from carney.db.models import ParseError, SourceState

#: Longest traceback kept per failure.
_MAX_DETAIL = 20_000


def get_state(session: Session, source: str, key: str) -> dict[str, Any] | None:
    return session.scalar(
        select(SourceState.value).where(SourceState.source == source, SourceState.key == key)
    )


def get_states(session: Session, source: str, prefix: str) -> dict[str, dict[str, Any]]:
    """Every state of ``source`` whose key starts with ``prefix``."""
    rows = session.execute(
        select(SourceState.key, SourceState.value).where(
            SourceState.source == source, SourceState.key.startswith(prefix, autoescape=True)
        )
    )
    return dict(rows.all())


def put_state(session: Session, source: str, key: str, value: dict[str, Any]) -> None:
    stmt = insert(SourceState).values(source=source, key=key, value=value)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SourceState.source, SourceState.key],
        set_={"value": stmt.excluded.value, "updated_at": func.now()},
    )
    session.execute(stmt)


def record_failure(
    session: Session,
    *,
    source: str,
    document_key: str,
    stage: str,
    error: BaseException | str,
    url: str | None = None,
    raw_document_id: int | None = None,
    parser_version: str | None = None,
) -> None:
    """Record (or update) why a document failed at ``stage`` (fetch, parse or load)."""
    if isinstance(error, BaseException):
        error_type = type(error).__name__
        message = str(error) or error_type
        detail = "".join(traceback.format_exception(error))[-_MAX_DETAIL:]
    else:
        error_type, message, detail = "Error", error, None
    values = {
        "stage": stage,
        "error_type": error_type[:128],
        "message": message[:4000],
        "detail": detail,
        "url": url,
        "raw_document_id": raw_document_id,
        "parser_version": parser_version,
    }
    stmt = insert(ParseError).values(source=source, document_key=document_key, **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ParseError.source, ParseError.document_key],
        set_={
            **{k: stmt.excluded[k] for k in values if k != "raw_document_id"},
            "raw_document_id": func.coalesce(
                stmt.excluded.raw_document_id, ParseError.raw_document_id
            ),
            "attempts": ParseError.attempts + 1,
            "last_seen_at": func.now(),
            "resolved_at": None,
        },
    )
    session.execute(stmt)


def resolve_failure(session: Session, *, source: str, document_key: str) -> None:
    """Mark a document's failure resolved (it has since been processed successfully)."""
    session.execute(
        update(ParseError)
        .where(
            ParseError.source == source,
            ParseError.document_key == document_key,
            ParseError.resolved_at.is_(None),
        )
        .values(resolved_at=func.now())
    )
