from __future__ import annotations

import hashlib
import stat
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carney.archive import RawArchive
from carney.db.models import RawDocument

pytestmark = pytest.mark.db

URL = "https://www.sec.gov/Archives/edgar/data/1/0000000001-24-000001.txt"


def test_text_is_compressed_and_read_back(db: Session, tmp_path: Path) -> None:
    archive = RawArchive(tmp_path)
    content = b"<SEC-DOCUMENT>" + b"x" * 5000
    doc = archive.put(db, source="sec", url=URL, content=content, content_type="text/plain")
    sha = hashlib.sha256(content).hexdigest()
    assert doc.id is not None
    assert (doc.sha256, doc.compression, doc.size_bytes) == (sha, "zstd", len(content))
    assert doc.storage_path == f"sec/{sha[:2]}/{sha}.zst"
    assert doc.stored_bytes < doc.size_bytes
    path = archive.path_of(doc)
    assert stat.S_IMODE(path.stat().st_mode) == 0o444
    assert archive.read(doc) == content


def test_same_url_and_content_is_stored_once(db: Session, tmp_path: Path) -> None:
    archive = RawArchive(tmp_path)
    first = archive.put(db, source="sec", url=URL, content=b"same")
    mtime = archive.path_of(first).stat().st_mtime_ns
    again = archive.put(db, source="sec", url=URL, content=b"same")
    assert again.id == first.id
    # Same bytes from another URL: a second record pointing at the same file.
    other = archive.put(db, source="sec", url=URL + "?v=2", content=b"same")
    assert other.id != first.id
    assert other.storage_path == first.storage_path
    assert archive.path_of(first).stat().st_mtime_ns == mtime
    # Changed content at the same URL is a new version, not an overwrite.
    changed = archive.put(db, source="sec", url=URL, content=b"changed")
    assert changed.storage_path != first.storage_path
    assert archive.read(first) == b"same"
    count = db.scalar(select(func.count()).select_from(RawDocument).where(RawDocument.url == URL))
    assert count == 2


def test_precompressed_content_is_stored_as_is(db: Session, tmp_path: Path) -> None:
    archive = RawArchive(tmp_path)
    doc = archive.put(
        db, source="sec", url="https://www.sec.gov/files/a.zip", content=b"PK\x03\x04"
    )
    assert doc.compression == "none"
    assert doc.storage_path.endswith(".bin")
    assert archive.read(doc) == b"PK\x03\x04"


def test_put_file_moves_large_downloads(db: Session, tmp_path: Path) -> None:
    archive = RawArchive(tmp_path / "raw")
    url = "https://www.sec.gov/files/2024q4_form345.zip"
    download = tmp_path / "download.zip"
    download.write_bytes(b"PK" + b"z" * 100)
    sha = hashlib.sha256(download.read_bytes()).hexdigest()
    doc = archive.put_file(db, source="sec", url=url, path=download, sha256=sha)
    assert not download.exists()
    assert (doc.size_bytes, doc.compression) == (102, "none")
    assert archive.read(doc) == b"PK" + b"z" * 100
    # Downloading the same file again keeps the existing record and drops the new copy.
    download.write_bytes(b"PK" + b"z" * 100)
    again = archive.put_file(db, source="sec", url=url, path=download, sha256=sha)
    assert again.id == doc.id
    assert not download.exists()
