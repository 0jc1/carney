"""The House Clerk's yearly filing index (DS-6): ``{YEAR}FD.zip`` holds ``{YEAR}FD.xml``, one
``<Member>`` per filing: the filer's name, ``StateDst`` ("MO04"), the filing type, the filing
date and the document ID.

Only periodic transaction reports (type ``P``) are kept. Electronic ones have 8-digit IDs starting
with 2 and are PDFs with text; the rest (7 digits, starting with 8 or 9) were filed on paper and
are scans.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

from carney.xmlsafe import UnsafeXmlError, iter_elements

BASE_URL = "https://disclosures-clerk.house.gov/public_disc"
PTR = "P"
ELECTRONIC = "electronic"
PAPER = "paper"
#: Larger zips are refused (the 2026 index is about 70 KB).
MAX_ZIP_BYTES = 20 * 1024 * 1024


class IndexFormatError(ValueError):
    pass


def index_url(year: int) -> str:
    return f"{BASE_URL}/financial-pdfs/{year}FD.zip"


def kind_of(doc_id: str) -> str:
    return ELECTRONIC if len(doc_id) == 8 and doc_id.startswith("2") else PAPER


def document_url(year: int, doc_id: str) -> str:
    """Every PTR, electronic or scanned, is under ``ptr-pdfs`` (other reports are under
    ``financial-pdfs``)."""
    return f"{BASE_URL}/ptr-pdfs/{year}/{doc_id}.pdf"


@dataclass(frozen=True)
class IndexEntry:
    doc_id: str
    year: int
    prefix: str | None
    last_name: str
    first_name: str
    suffix: str | None
    state_dst: str | None
    filing_date: date

    @property
    def kind(self) -> str:
        return kind_of(self.doc_id)

    @property
    def url(self) -> str:
        return document_url(self.year, self.doc_id)

    @property
    def name(self) -> str:
        parts = (self.prefix, self.first_name, self.last_name, self.suffix)
        return " ".join(p for p in parts if p)


def _text(element, tag: str) -> str | None:
    child = element.find(tag)
    value = (child.text or "").strip() if child is not None else ""
    return value or None


def parse_index(content: bytes, year: int) -> list[IndexEntry]:
    """The PTRs in a yearly index zip."""
    if len(content) > MAX_ZIP_BYTES:
        raise IndexFormatError(f"index zip is {len(content)} bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        name = next(n for n in archive.namelist() if n.lower().endswith(".xml"))
        info = archive.getinfo(name)
        if info.file_size > 10 * MAX_ZIP_BYTES:
            raise IndexFormatError(f"{name} is {info.file_size} bytes")
        xml = archive.read(name)
    except (zipfile.BadZipFile, StopIteration, KeyError) as exc:
        raise IndexFormatError(f"not the House index zip: {exc}") from exc
    entries = []
    try:
        for member in iter_elements(xml, "Member"):
            if _text(member, "FilingType") != PTR:
                continue
            doc_id, filed, last = (
                _text(member, "DocID"),
                _text(member, "FilingDate"),
                _text(member, "Last"),
            )
            if not doc_id or not filed or not last or not doc_id.isdigit():
                raise IndexFormatError(f"incomplete entry: {doc_id!r} {filed!r} {last!r}")
            try:
                filing_date = datetime.strptime(filed, "%m/%d/%Y").date()  # noqa: DTZ007
            except ValueError as exc:
                raise IndexFormatError(f"bad filing date {filed!r}") from exc
            entries.append(
                IndexEntry(
                    doc_id=doc_id,
                    year=int(_text(member, "Year") or year),
                    prefix=_text(member, "Prefix"),
                    last_name=last,
                    first_name=_text(member, "First") or "",
                    suffix=_text(member, "Suffix"),
                    state_dst=_text(member, "StateDst"),
                    filing_date=filing_date,
                )
            )
    except UnsafeXmlError as exc:
        raise IndexFormatError(str(exc)) from exc
    return entries
