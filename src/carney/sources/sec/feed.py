"""EDGAR's "latest filings" Atom feed: the quickest way to learn about new filings (ING-1).

Each filing is listed once per associated company (e.g. the issuer and each reporting owner of a
Form 4), newest first, with its acceptance time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlencode

from carney.sources.sec.edgar import normalize_cik
from carney.xmlsafe import parse_xml, strip_namespaces

FEED_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
#: Largest page the feed serves.
PAGE_SIZE = 100

_TITLE_RE = re.compile(
    r"^(?P<form>.+?) - (?P<name>.*) \((?P<cik>\d{1,10})\) \((?P<role>[^)]*)\)\s*$"
)
_ACCESSION_RE = re.compile(r"accession-number=(\d{10}-\d{2}-\d{6})")
_FILED_RE = re.compile(r"Filed:\s*(?:</b>)?\s*(\d{4}-\d{2}-\d{2})")


def current_feed_url(form_type: str, *, start: int = 0, count: int = PAGE_SIZE) -> str:
    query = {
        "action": "getcurrent",
        "type": form_type,
        "company": "",
        "dateb": "",
        "owner": "include",
        "start": start,
        "count": count,
        "output": "atom",
    }
    return f"{FEED_URL}?{urlencode(query)}"


@dataclass(frozen=True)
class FeedEntry:
    accession: str
    form_type: str
    cik: str
    name: str
    #: Issuer, Reporting, Filer, Subject, ...
    role: str
    filed_date: date | None
    accepted_at: datetime | None


def parse_current_feed(data: bytes) -> list[FeedEntry]:
    """Entries of one feed page, in feed order (newest first). Unparseable entries are skipped."""
    root = strip_namespaces(parse_xml(data))
    entries: list[FeedEntry] = []
    for el in root.iterfind("entry"):
        title = _TITLE_RE.match((el.findtext("title") or "").strip())
        accession = _ACCESSION_RE.search(el.findtext("id") or "")
        if not title or not accession:
            continue
        category = el.find("category")
        form_type = (category.get("term") if category is not None else None) or title["form"]
        filed = _FILED_RE.search(el.findtext("summary") or "")
        updated = (el.findtext("updated") or "").strip()
        try:
            accepted_at = datetime.fromisoformat(updated) if updated else None
        except ValueError:
            accepted_at = None
        entries.append(
            FeedEntry(
                accession=accession.group(1),
                form_type=form_type.strip().upper(),
                cik=normalize_cik(title["cik"]),
                name=title["name"].strip(),
                role=title["role"].strip(),
                filed_date=date.fromisoformat(filed.group(1)) if filed else None,
                accepted_at=accepted_at,
            )
        )
    return entries
