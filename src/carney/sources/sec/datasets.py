"""SEC bulk data set zips (Form 3/4/5 and Form 13F): download once, archive, remember (ING-5).

Each zip is downloaded to the scratch directory, moved into the raw archive, and recorded in
``source_state`` under ``dataset:<label>``, so later runs (and ``--force`` reloads) read the
archived copy instead of downloading it again.
"""

from __future__ import annotations

from pathlib import Path

from carney.db.models import RawDocument
from carney.ingest.bookkeeping import get_state, put_state
from carney.ingest.runs import Run
from carney.sources.sec.context import SecContext
from carney.sources.sec.queue import ARCHIVE_SOURCE


class DatasetMissingError(ValueError):
    pass


def dataset_file(
    ctx: SecContext,
    run: Run,
    *,
    source: str,
    label: str,
    url: str,
    filename: str,
    force: bool = False,
) -> tuple[Path, int]:
    """The data set zip in the archive, downloaded unless an archived copy is recorded.

    Returns its path and ``raw_document`` id. ``force`` downloads it again.
    """
    key = f"dataset:{label}"
    with ctx.sessions() as session:
        state = get_state(session, source, key) or {}
        doc_id = state.get("raw_document_id")
        doc = session.get(RawDocument, doc_id) if doc_id and not force else None
        if doc is not None and ctx.archive.path_of(doc).exists():
            return ctx.archive.path_of(doc), doc.id
    ctx.tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = ctx.tmp_dir / filename
    run.note(stage=f"downloading {label}")
    downloaded = ctx.client.download(url, tmp)
    if downloaded is None:
        raise DatasetMissingError(f"{url} not found")
    sha256, size = downloaded
    with ctx.sessions() as session:
        doc = ctx.archive.put_file(
            session,
            source=ARCHIVE_SOURCE,
            url=url,
            path=tmp,
            sha256=sha256,
            content_type="application/zip",
        )
        put_state(session, source, key, {"status": "downloaded", "raw_document_id": doc.id})
        session.commit()
        run.add(datasets_downloaded=1, bytes_downloaded=size)
        return ctx.archive.path_of(doc), doc.id
