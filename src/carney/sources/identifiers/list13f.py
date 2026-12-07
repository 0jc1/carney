"""SEC's Official List of Section 13(f) Securities (DS-5): the securities 13F reports cover,
by CUSIP, with the issuer's name and the class, published quarterly.

The text files (``13flist2026q3.txt``, since 2020) are fixed width, 80 characters a line::

    037833100*APPLE INC                     COM                                    E
    B38564908 CMB.TECH NV                   CALL                                   E
    F70289107 PASQAL HLDG SA                ORDINARY SHARE             *A*         E

CUSIP (0-9), ``*`` when options on it are listed (9), issuer name (10-38), class or description
(39-66), ``*A*``/``*D*`` when added or deleted this quarter (67-69). Options have CUSIPs of their
own (descriptions CALL and PUT); 13F reports use the underlying's, so they are left out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The list's page; links to every quarter's files.
LIST_PAGE = (
    "https://www.sec.gov/rules-regulations/staff-guidance/official-list-section-13f-securities"
)
_LINK = re.compile(
    r'href="(?P<path>/files/investment/13flist(?P<year>\d{4})q(?P<q>[1-4])[^"]*\.txt)"'
)


@dataclass(frozen=True)
class ListedSecurity:
    cusip: str
    name: str
    title_of_class: str
    has_options: bool
    #: added | deleted (this quarter) | None
    change: str | None


@dataclass(frozen=True)
class ListFile:
    label: str
    url: str


def latest_list(html: str) -> ListFile | None:
    """The newest text list linked from the list's page."""
    found = [(int(m["year"]), int(m["q"]), m["path"]) for m in _LINK.finditer(html)]
    if not found:
        return None
    year, quarter, path = max(found)
    return ListFile(label=f"{year}q{quarter}", url=f"https://www.sec.gov{path}")


def parse_list(content: bytes) -> list[ListedSecurity]:
    """Every security on the list, options aside."""
    found = []
    for line in content.decode("latin-1").splitlines():
        if len(line) < 40 or not line[:9].strip():
            continue
        cusip = line[:9].strip().upper()
        description = " ".join(line[39:67].split())
        if description in ("CALL", "PUT") or len(cusip) != 9:
            continue
        flag = line[60:75]
        found.append(
            ListedSecurity(
                cusip=cusip,
                name=" ".join(line[10:39].split()),
                title_of_class=description,
                has_options=line[9] == "*",
                change="added" if "*A*" in flag else "deleted" if "*D*" in flag else None,
            )
        )
    return found
