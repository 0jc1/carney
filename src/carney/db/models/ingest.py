"""Ingestion bookkeeping: raw documents, runs, cursors, parse errors, rate limiting (§3.1)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from carney.db.base import Base, bigint_pk, created_at_column, updated_at_column

_EMPTY_JSON = text("'{}'::jsonb")


class RawDocument(Base):
    """A fetched document, stored write-once in the archive (ING-5, NF-R4)."""

    __tablename__ = "raw_document"
    __table_args__ = (
        UniqueConstraint("url", "sha256"),
        Index(None, "source", "fetched_at"),
    )

    id: Mapped[int] = bigint_pk()
    source: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    #: Path relative to the archive root (``<data_dir>/raw``).
    storage_path: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str | None] = mapped_column(String(100))
    compression: Mapped[str] = mapped_column(String(10))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    stored_bytes: Mapped[int] = mapped_column(BigInteger)
    fetched_at: Mapped[datetime] = mapped_column(server_default=func.now())


class IngestRun(Base):
    """One execution of an ingestion job, shown on the status page (ING-10)."""

    __tablename__ = "ingest_run"
    __table_args__ = (Index(None, "source", "started_at"), Index(None, "status"))

    id: Mapped[int] = bigint_pk()
    source: Mapped[str] = mapped_column(String(64))
    #: backfill | incremental | reparse | rebuild | ...
    kind: Mapped[str] = mapped_column(String(32))
    #: running | succeeded | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), server_default="running")
    triggered_by: Mapped[str] = mapped_column(String(16), server_default="schedule")
    params: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    stats: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    heartbeat_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class SourceState(Base):
    """Durable per-source cursors so backfills resume where they stopped (ING-2, NF-R1)."""

    __tablename__ = "source_state"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(server_default=_EMPTY_JSON)
    updated_at: Mapped[datetime] = updated_at_column()


class ParseError(Base):
    """A document that failed to fetch, parse or load, retryable after fixes (ING-7)."""

    __tablename__ = "parse_error"
    __table_args__ = (
        UniqueConstraint("source", "document_key"),
        Index(None, "source", "resolved_at"),
    )

    id: Mapped[int] = bigint_pk()
    source: Mapped[str] = mapped_column(String(64))
    #: Accession number or source document id.
    document_key: Mapped[str] = mapped_column(String(128))
    url: Mapped[str | None] = mapped_column(Text)
    raw_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_document.id", ondelete="SET NULL")
    )
    #: fetch | parse | load
    stage: Mapped[str] = mapped_column(String(16))
    error_type: Mapped[str] = mapped_column(String(128))
    message: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)
    parser_version: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, server_default="1")
    first_seen_at: Mapped[datetime] = created_at_column()
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    resolved_at: Mapped[datetime | None]


class RateLimiterSlot(Base):
    """Cross-process request pacing for a remote host (ING-4). See ``carney.net.ratelimit``."""

    __tablename__ = "rate_limiter"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    next_slot: Mapped[datetime] = mapped_column(server_default=func.now())
