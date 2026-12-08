"""Senate eFD report pages (CG-2).

An electronic periodic transaction report (``/search/view/ptr/{id}/``) is an HTML page: a title
("Periodic Transaction Report for 01/02/2026", with "(Amendment 1)" for amendments), the filer
("The Honorable Tommy Tuberville (Tuberville, Tommy)"), the filing time ("Filed 01/05/2026 @
10:23 AM"), and a table: #, Transaction Date, Owner, Ticker, Asset Name, Asset Type, Type, Amount,
Comment. A cell with nothing in it reads "--".

A scanned report (``/search/view/paper/{id}/``) is a page of images, one per page: it is listed
as unparsed with its page count (CG-4).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

import lxml.html
from lxml import etree

from carney.sources.congress import assets
from carney.sources.congress.amounts import AmountError, parse_amount
from carney.sources.congress.model import TxnRow

PARSER_VERSION = "senate-ptr-1"
MAX_BYTES = 5 * 1024 * 1024
#: Rows beyond this are refused (NF-S4): real reports have at most a few hundred.
MAX_ROWS = 5000

COLUMNS = (
    "#",
    "transaction date",
    "owner",
    "ticker",
    "asset name",
    "asset type",
    "type",
    "amount",
    "comment",
)
OWNERS = {"self": "self", "spouse": "spouse", "joint": "joint", "child": "dependent"}
TYPES = {
    "purchase": "purchase",
    "sale (full)": "sale",
    "sale": "sale",
    "sale (partial)": "partial_sale",
    "exchange": "exchange",
}
_FILED = re.compile(r"Filed\s+(\d{1,2}/\d{1,2}/\d{4})")
_AMENDMENT = re.compile(r"\bAmendment\b", re.IGNORECASE)


class SenateParseError(ValueError):
    pass


@dataclass
class SenatePtr:
    title: str
    filer: str
    filed_on: date | None
    amendment: bool
    rows: list[TxnRow] = field(default_factory=list)


def _page(content: bytes) -> lxml.html.HtmlElement:
    if len(content) > MAX_BYTES:
        raise SenateParseError(f"page is {len(content)} bytes (allowed {MAX_BYTES})")
    try:
        return lxml.html.fromstring(
            content, parser=lxml.html.HTMLParser(no_network=True, remove_comments=True)
        )
    except (etree.ParserError, ValueError) as exc:
        raise SenateParseError(f"not an HTML page: {exc}") from exc


def _text(element) -> str:
    return " ".join(element.text_content().split())


def _value(text: str) -> str | None:
    return None if text in ("", "--", "N/A") else text


def _date(text: str, what: str) -> date:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()  # noqa: DTZ007
    except ValueError as exc:
        raise SenateParseError(f"bad {what} {text!r}") from exc


def parse_senate_ptr(content: bytes) -> SenatePtr:
    page = _page(content)
    titles = page.xpath("//h1")
    title = _text(titles[0]) if titles else ""
    if "Periodic Transaction Report" not in title:
        raise SenateParseError(f"not a periodic transaction report: {title[:80]!r}")
    filers = page.xpath('//h2[contains(@class, "filedReport")]') or page.xpath("//h2")
    filed = _FILED.search(_text(page))
    report = SenatePtr(
        title=title,
        filer=_text(filers[0]) if filers else "",
        filed_on=_date(filed.group(1), "filing date") if filed else None,
        amendment=bool(_AMENDMENT.search(title)),
    )
    tables = [
        t
        for t in page.xpath("//table")
        if [_text(th).lower() for th in t.xpath(".//thead//th")][:3]
        == ["#", "transaction date", "owner"]
    ]
    if len(tables) != 1:
        raise SenateParseError(f"expected one transactions table, found {len(tables)}")
    headers = [_text(th).lower() for th in tables[0].xpath(".//thead//th")]
    if tuple(headers[: len(COLUMNS)]) != COLUMNS:
        raise SenateParseError(f"unexpected columns: {headers}")
    rows = tables[0].xpath(".//tbody/tr")
    if len(rows) > MAX_ROWS:
        raise SenateParseError(f"{len(rows)} rows (allowed {MAX_ROWS})")
    for number, tr in enumerate(rows, start=1):
        cells = [_text(td) for td in tr.xpath("./td")]
        if len(cells) < len(COLUMNS):
            raise SenateParseError(f"row {number} has {len(cells)} cells")
        report.rows.append(_row(number, cells, report.amendment))
    return report


def _row(number: int, cells: list[str], amendment: bool) -> TxnRow:
    _, traded, owner, ticker, asset_name, asset_type, kind, amount_text, comment = cells[:9]
    owner_key = OWNERS.get(owner.lower())
    if owner_key is None:
        raise SenateParseError(f"row {number}: unknown owner {owner!r}")
    txn_type = TYPES.get(kind.lower())
    if txn_type is None:
        raise SenateParseError(f"row {number}: unknown type {kind!r}")
    try:
        amount = parse_amount(amount_text)
    except AmountError as exc:
        raise SenateParseError(f"row {number}: {exc}") from exc
    stated = assets.clean_ticker(_value(ticker) or "") if _value(ticker) else None
    asset_text = _value(asset_name) or ticker
    if not asset_text:
        raise SenateParseError(f"row {number} names no asset")
    return TxnRow(
        row_no=number,
        clerk_id=None,
        owner=owner_key,
        asset_text=asset_text,
        stated_ticker=stated,
        asset_type=(_value(asset_type) or "")[:64] or None,
        asset_class=assets.senate_class(asset_type),
        txn_type=txn_type,
        txn_date=_date(traded, f"row {number} transaction date"),
        notification_date=None,
        amount_low=amount.low,
        amount_high=amount.high,
        amount_text=amount.text,
        filing_status="amended" if amendment else "new",
        comment=_value(comment),
    )


def paper_pages(content: bytes) -> int:
    """How many page images a scanned report's page shows."""
    page = _page(content)
    return len(page.xpath('//img[contains(@src, "/media/") or contains(@class, "filingImage")]'))
