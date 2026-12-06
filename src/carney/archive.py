"""Write-once archive of every fetched document (ING-5, NF-R4).

Files are content-addressed (``<source>/<sha256[:2]>/<sha256>.<ext>``) under
``<data_dir>/raw`` and recorded in ``raw_document`` with the URL they came from. Text is stored
zstd-compressed; already-compressed formats (zip, gzip) are stored as-is. Stored files are never
rewritten, and are made read-only.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

import zstandard
from sqlalchemy import select
from sqlalchemy.orm import Session

from carney.db.models import RawDocument

_PRECOMPRESSED_SUFFIXES = (".zip", ".gz", ".zst", ".7z", ".png", ".jpg", ".jpeg")
_PRECOMPRESSED_TYPES = ("application/zip", "application/gzip", "application/x-gzip")
#: Refuse to decompress archived text beyond this size (defense against decompression bombs).
MAX_DECOMPRESSED_BYTES = 512 * 1024 * 1024


def _is_precompressed(url: str, content_type: str | None) -> bool:
    path = url.split("?", 1)[0].lower()
    if path.endswith(_PRECOMPRESSED_SUFFIXES):
        return True
    return bool(content_type and content_type.split(";")[0].strip() in _PRECOMPRESSED_TYPES)


class RawArchive:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path_of(self, doc: RawDocument) -> Path:
        return self.root / doc.storage_path

    def _existing(self, session: Session, url: str, sha256: str) -> RawDocument | None:
        return session.scalar(
            select(RawDocument).where(RawDocument.url == url, RawDocument.sha256 == sha256)
        )

    def _write_once(self, rel: str, data: bytes) -> None:
        dest = self.root / rel
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.chmod(0o444)
        tmp.replace(dest)

    def put(
        self,
        session: Session,
        *,
        source: str,
        url: str,
        content: bytes,
        content_type: str | None = None,
    ) -> RawDocument:
        """Archive ``content`` fetched from ``url``; returns the (possibly existing) record."""
        sha256 = hashlib.sha256(content).hexdigest()
        existing = self._existing(session, url, sha256)
        if existing is not None:
            return existing
        if _is_precompressed(url, content_type):
            compression, stored, ext = "none", content, "bin"
        else:
            compression = "zstd"
            stored = zstandard.ZstdCompressor(level=6).compress(content)
            ext = "zst"
        rel = f"{source}/{sha256[:2]}/{sha256}.{ext}"
        self._write_once(rel, stored)
        doc = RawDocument(
            source=source,
            url=url,
            sha256=sha256,
            storage_path=rel,
            content_type=content_type,
            compression=compression,
            size_bytes=len(content),
            stored_bytes=len(stored),
        )
        session.add(doc)
        session.flush()
        return doc

    def put_file(
        self,
        session: Session,
        *,
        source: str,
        url: str,
        path: Path,
        sha256: str,
        content_type: str | None = None,
    ) -> RawDocument:
        """Archive a large, already-compressed file (e.g. a downloaded zip) without reading it."""
        existing = self._existing(session, url, sha256)
        if existing is not None:
            path.unlink(missing_ok=True)
            return existing
        rel = f"{source}/{sha256[:2]}/{sha256}.bin"
        dest = self.root / rel
        size = path.stat().st_size
        if dest.exists():
            path.unlink()
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(path, dest)
            dest.chmod(0o444)
        doc = RawDocument(
            source=source,
            url=url,
            sha256=sha256,
            storage_path=rel,
            content_type=content_type,
            compression="none",
            size_bytes=size,
            stored_bytes=size,
        )
        session.add(doc)
        session.flush()
        return doc

    def read(self, doc: RawDocument) -> bytes:
        data = self.path_of(doc).read_bytes()
        if doc.compression == "zstd":
            return zstandard.ZstdDecompressor().decompress(
                data, max_output_size=MAX_DECOMPRESSED_BYTES
            )
        return data
