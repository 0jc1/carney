"""The Senate's Electronic Financial Disclosure search (efdsearch.senate.gov).

The documented flow, as a browser does it:

1. ``GET /search/home/`` shows the prohibition statement in a form with a CSRF token.
2. ``POST /search/home/`` with ``prohibition_agreement=1`` and the token agrees to it; the
   session cookie then allows searching.
3. ``POST /search/report/data/`` (the search page's DataTables endpoint) lists reports of a type
   filed between two dates, 100 at a time: each row has the filer's first and last name, their
   office, a link to the report and the date it was received. Periodic transaction reports are
   type 11.
4. ``GET /search/view/ptr/{id}/`` is an electronic report (an HTML table);
   ``/search/view/paper/{id}/`` is a scanned one (page images).

The site answers scripted requests with 403 from some networks. carney then stops: it never
retries around a refusal, changes how it identifies itself, or solves a challenge (NF-C2). A page
that isn't what this flow expects (a challenge, a redesign) is treated the same way.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime

import lxml.html
from lxml import etree

from carney.net.congress import CongressClient, CongressHttpError, Fetched

BASE_URL = "https://efdsearch.senate.gov"
HOME_URL = f"{BASE_URL}/search/home/"
SEARCH_URL = f"{BASE_URL}/search/"
DATA_URL = f"{BASE_URL}/search/report/data/"
PTR_REPORT_TYPE = 11
PAGE_SIZE = 100
#: Search pages and report pages are small; anything bigger is not what we asked for.
MAX_PAGE_BYTES = 10 * 1024 * 1024
ELECTRONIC, PAPER = "electronic", "paper"

_LINK = re.compile(r"""href=["'](/search/view/(ptr|paper)/([0-9a-fA-F-]{8,64})/?)["']""")
_OFFICE = re.compile(r"^\s*(?P<last>[^,(]+),\s*(?P<first>[^(]+?)\s*\((?P<role>[^)]*)\)\s*$")


class SenateUnavailableError(RuntimeError):
    """The eFD can't be used: it refused access, or answered with a page this flow doesn't
    expect. carney stops and says why (NF-C2)."""


class SenateFormatError(ValueError):
    """A search answer this module can't read."""


@dataclass(frozen=True)
class Listed:
    """A report in the search results."""

    doc_id: str
    kind: str
    url: str
    first_name: str
    last_name: str
    #: "Tuberville, Tommy (Senator)" as the search shows it.
    office: str
    received: date

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


def _parser() -> lxml.html.HTMLParser:
    return lxml.html.HTMLParser(no_network=True, remove_comments=True)


def csrf_token(html: bytes) -> str:
    """The CSRF token of the terms form on the home page."""
    try:
        page = lxml.html.fromstring(html, parser=_parser())
    except (etree.ParserError, ValueError) as exc:
        raise SenateUnavailableError(f"the eFD home page couldn't be read: {exc}") from exc
    agreement = page.xpath('//input[@name="prohibition_agreement"]')
    token = page.xpath('//input[@name="csrfmiddlewaretoken"]/@value')
    if not agreement or not token:
        raise SenateUnavailableError(
            "the eFD home page has no terms form (a challenge, or the site changed)"
        )
    return str(token[0])


def _text(cell: object) -> str:
    if not isinstance(cell, str):
        return ""
    return " ".join(lxml.html.fromstring(f"<div>{cell}</div>").text_content().split())


def parse_search(content: bytes) -> tuple[int, list[Listed]]:
    """A page of search results: the total and the reports on it."""
    try:
        document = json.loads(content)
        total = int(document["recordsFiltered"])
        rows = document["data"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SenateFormatError(f"not an eFD search answer: {exc}") from exc
    found = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            raise SenateFormatError(f"unexpected search row: {row!r}")
        link = _LINK.search(str(row[3]))
        if link is None:
            raise SenateFormatError(f"no report link in {row[3]!r}")
        path, kind, doc_id = link.groups()
        try:
            received = datetime.strptime(_text(row[4]), "%m/%d/%Y").date()  # noqa: DTZ007
        except ValueError as exc:
            raise SenateFormatError(f"bad received date {row[4]!r}") from exc
        found.append(
            Listed(
                # Without its dashes a UUID fits ``filing.accession`` (32 characters).
                doc_id=doc_id.replace("-", "").lower(),
                kind=ELECTRONIC if kind == "ptr" else PAPER,
                url=f"{BASE_URL}{path if path.endswith('/') else path + '/'}",
                first_name=_text(row[0]),
                last_name=_text(row[1]),
                office=_text(row[2]),
                received=received,
            )
        )
    return total, found


def office_names(office: str) -> tuple[str, str] | None:
    """(last, first) from "Tuberville, Tommy (Senator)"."""
    match = _OFFICE.match(office)
    return (match["last"].strip(), match["first"].strip()) if match else None


class SenateSession:
    """One agreed session with the eFD."""

    def __init__(self, client: CongressClient) -> None:
        self.client = client
        self._token: str | None = None

    def _refused(self, exc: CongressHttpError) -> SenateUnavailableError:
        return SenateUnavailableError(
            f"the eFD refused access (HTTP {exc.status}); carney doesn't work around that"
        )

    def open(self) -> None:
        """Agree to the terms, as the search page asks. Raises SenateUnavailableError."""
        try:
            home = self.client.get(HOME_URL, max_bytes=MAX_PAGE_BYTES)
            if home is None:
                raise SenateUnavailableError("the eFD home page is gone (404)")
            token = csrf_token(home.content)
            agreed = self.client.post(
                HOME_URL,
                {"csrfmiddlewaretoken": token, "prohibition_agreement": "1"},
                max_bytes=MAX_PAGE_BYTES,
                headers={"Referer": HOME_URL},
            )
        except CongressHttpError as exc:
            if exc.refused:
                raise self._refused(exc) from exc
            raise
        if agreed is None:
            raise SenateUnavailableError("the eFD terms form is gone (404)")
        # The site's CSRF cookie is the token for the search from now on.
        self._token = self.client.cookies.get("csrftoken") or token

    def _ensure(self) -> None:
        if self._token is None:
            self.open()

    def search(self, start: date, end: date, offset: int = 0) -> tuple[int, list[Listed]]:
        """A page of the PTRs received between two dates (inclusive)."""
        self._ensure()
        data = {
            "start": str(offset),
            "length": str(PAGE_SIZE),
            "report_types": f"[{PTR_REPORT_TYPE}]",
            "filer_types": "[]",
            "submitted_start_date": f"{start:%m/%d/%Y} 00:00:00",
            "submitted_end_date": f"{end:%m/%d/%Y} 23:59:59",
            "candidate_state": "",
            "senator_state": "",
            "office_id": "",
            "first_name": "",
            "last_name": "",
            "csrfmiddlewaretoken": self._token or "",
        }
        try:
            answer = self.client.post(
                DATA_URL,
                data,
                max_bytes=MAX_PAGE_BYTES,
                headers={"Referer": SEARCH_URL, "X-CSRFToken": self._token or ""},
            )
        except CongressHttpError as exc:
            if exc.refused:
                raise self._refused(exc) from exc
            raise
        if answer is None:
            raise SenateUnavailableError("the eFD search is gone (404)")
        try:
            return parse_search(answer.content)
        except SenateFormatError as exc:
            # The search answering HTML (the terms page again, a challenge) means no session.
            raise SenateUnavailableError(f"the eFD search answered something else: {exc}") from exc

    def listed(self, start: date, end: date) -> list[Listed]:
        """Every PTR received between two dates."""
        found: list[Listed] = []
        offset = 0
        while True:
            total, page = self.search(start, end, offset)
            found.extend(page)
            offset += len(page)
            if not page or offset >= total:
                return found

    def fetch(self, url: str, max_bytes: int) -> Fetched | None:
        """A report page. A page that is the terms form again means the session ended."""
        self._ensure()
        fetched = self.client.get(url, max_bytes=max_bytes, headers={"Referer": SEARCH_URL})
        if fetched is not None and b'name="prohibition_agreement"' in fetched.content:
            raise SenateUnavailableError("the eFD asked to agree to its terms again")
        return fetched
