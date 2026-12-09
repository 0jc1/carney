"""Read Schedules 13D and 13G from an EDGAR full submission (13D-1, 13D-2).

Filings since December 2024 carry structured XML (``SCHEDULE 13D``, ``SCHEDULE 13G``): every
field is read from it, with high confidence. Older filings (``SC 13D``, ``SC 13G``) are HTML or
plain text. Their header still names the subject company and who filed; the shares and percent
of class are read best-effort from each reporting person's cover page (row 11 and row 13 of a
13D, rows 9 and 11 of a 13G), with a confidence flag: high when every cover page gave both, low
when only some values were found, none when nothing was.
"""

from __future__ import annotations

import html
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from carney.sources.identifiers import cusip as cusips
from carney.sources.sec.edgar import (
    _SIC_RE,
    Submission,
    SubmissionHeader,
    normalize_cik,
    parse_submission,
)
from carney.sources.sec.schedule13.model import (
    FORMS_13DG,
    HIGH,
    LOW,
    NONE,
    TEXT,
    XML,
    StakeFiling,
    StakePerson,
)
from carney.xmlsafe import parse_xml, strip_namespaces

#: Purpose texts are kept to this many characters.
PURPOSE_MAX = 20_000
#: Only this much of a legacy document is read: the cover pages and items come first.
TEXT_MAX = 2_000_000

_WS_RE = re.compile(r"[\s\xa0]+")


class Schedule13ParseError(ValueError):
    pass


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    text = _WS_RE.sub(" ", text).strip()
    return text or None


def _number(value: str | None) -> Decimal | None:
    if value is None:
        return None
    text = value.strip().replace(",", "").replace("$", "").rstrip("%").strip()
    if not text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def _percent(value: str | None) -> Decimal | None:
    number = _number(value)
    return number if number is not None and number <= 100 else None


def _us_date(value: str | None) -> date | None:
    """MM/DD/YYYY, as the schedules' XML writes dates."""
    if not value:
        return None
    try:
        month, day, year = (int(part) for part in value.strip().split("/"))
        return date(year, month, day)
    except ValueError:
        return None


def _cusip(value: str | None) -> str | None:
    if not value:
        return None
    found = cusips.normalize(value)
    return found.cusip


def _header_party(header: SubmissionHeader, section: str) -> tuple[str | None, str | None]:
    cik = header.first(section, "CENTRAL INDEX KEY")
    name = header.first(section, "COMPANY CONFORMED NAME")
    return (normalize_cik(cik) if cik else None), name


def _subject_sic(header: SubmissionHeader) -> tuple[str | None, str | None]:
    raw = header.first("SUBJECT COMPANY", "STANDARD INDUSTRIAL CLASSIFICATION")
    if not raw:
        return None, None
    match = _SIC_RE.search(raw)
    return (match.group(1) if match else None), (_SIC_RE.sub("", raw).strip() or None)


# --- XML (December 2024 onward) ---------------------------------------------------------------


def _text(el: etree._Element | None, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    return None if found is None else _clean("".join(found.itertext()))


def _all_text(el: etree._Element, path: str) -> list[str]:
    return [t for t in (_clean("".join(e.itertext())) for e in el.iterfind(path)) if t]


def _xml_persons(form: etree._Element) -> list[StakePerson]:
    persons = []
    # Schedule 13D: reportingPersons/reportingPersonInfo, with a CIK when the person has one.
    for i, el in enumerate(form.iterfind(".//reportingPersonInfo"), start=1):
        no_cik = (_text(el, "reportingPersonNoCIK") or "").upper() == "Y"
        cik = _text(el, "reportingPersonCIK")
        persons.append(
            StakePerson(
                row_no=i,
                name=_text(el, "reportingPersonName"),
                cik=normalize_cik(cik) if cik and not no_cik else None,
                sole_voting=_number(_text(el, "soleVotingPower")),
                shared_voting=_number(_text(el, "sharedVotingPower")),
                sole_dispositive=_number(_text(el, "soleDispositivePower")),
                shared_dispositive=_number(_text(el, "sharedDispositivePower")),
                shares=_number(_text(el, "aggregateAmountOwned")),
                percent=_percent(_text(el, "percentOfClass")),
                types=", ".join(_all_text(el, "typeOfReportingPerson")) or None,
            )
        )
    if persons:
        return persons
    # Schedule 13G: coverPageHeaderReportingPersonDetails, without CIKs.
    for i, el in enumerate(form.iterfind(".//coverPageHeaderReportingPersonDetails"), start=1):
        powers = el.find("reportingPersonBeneficiallyOwnedNumberOfShares")
        persons.append(
            StakePerson(
                row_no=i,
                name=_text(el, "reportingPersonName"),
                sole_voting=_number(_text(powers, "soleVotingPower")),
                shared_voting=_number(_text(powers, "sharedVotingPower")),
                sole_dispositive=_number(_text(powers, "soleDispositivePower")),
                shared_dispositive=_number(_text(powers, "sharedDispositivePower")),
                shares=_number(
                    _text(el, "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")
                ),
                percent=_percent(_text(el, "classPercent")),
                types=", ".join(_all_text(el, "typeOfReportingPerson")) or None,
            )
        )
    return persons


def _from_xml(xml: bytes, header: SubmissionHeader, base: dict) -> StakeFiling:
    root = strip_namespaces(parse_xml(xml))
    form = root.find("formData")
    if form is None:
        raise Schedule13ParseError("no formData in the schedule's XML")
    cover = form.find("coverPageHeader")
    issuer = cover.find("issuerInfo") if cover is not None else None
    issuer_cik = _text(issuer, "issuerCIK") or _text(issuer, "issuerCik")
    if issuer_cik:
        base["issuer_cik"] = normalize_cik(issuer_cik)
    base["issuer_name"] = _text(issuer, "issuerName") or base["issuer_name"]
    persons = _xml_persons(form)
    amendment_no = _text(form, ".//amendmentNo")
    purpose = _text(form, ".//item4/transactionPurpose")
    return StakeFiling(
        **base,
        method=XML,
        confidence=(
            HIGH
            if persons and all(p.shares is not None and p.percent is not None for p in persons)
            else LOW
            if any(p.shares is not None or p.percent is not None for p in persons)
            else NONE
        ),
        amendment_no=int(amendment_no) if amendment_no and amendment_no.isdigit() else None,
        previous_accession=_text(root, ".//previousAccessionNumber"),
        cusip=_cusip(_text(issuer, ".//issuerCusipNumber")),
        class_title=_text(cover, "securitiesClassTitle"),
        event_date=_us_date(
            _text(cover, "dateOfEvent") or _text(cover, "eventDateRequiresFilingThisStatement")
        ),
        purpose=purpose[:PURPOSE_MAX] if purpose else None,
        rule=", ".join(_all_text(form, ".//designateRulePursuantThisScheduleFiled")) or None,
        persons=persons,
    )


# --- legacy HTML and text ---------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]{0,2000}>", re.DOTALL)
_STYLE_RE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
#: A row label, the value that follows it within a few words (a name or footnote marker may
#: come first), and nothing that looks like the next row's number in between.
_SHARES_RE = re.compile(
    r"aggregate\s+amount\s+beneficially\s+owned\s+by\s+(?:each|the)?\s*reporting\s+persons?"
    r"[^0-9]{0,80}?(\d[\d,]*(?:\.\d+)?)",
    re.IGNORECASE,
)
_PERCENT_RE = re.compile(
    r"percent\s+of\s+(?:the\s+)?class\s+represented\s+by\s+(?:the\s+)?amount\s+in\s+row"
    r"\s*\(?\s*\d{1,2}\s*\)?[^0-9]{0,80}?(\d{1,3}(?:\.\d+)?)"
    # Not the next row's number ("12. Type of reporting person") when the percent is blank.
    r"(?!\d)(?![.)]?\s*type\b)\s*(%?)",
    re.IGNORECASE,
)
_NAME_RE = re.compile(
    r"names?\s+of\s+reporting\s+persons?\.?\s*"
    r"(?:(?:s\.s\.\s+or\s+)?i\.?r\.?s\.?\s+identification\s+nos?\.?\s+of\s+(?:the\s+)?above\s+"
    r"persons?\s*(?:\(entities\s+only\)\.?)?\s*)?"
    r"(.{2,100}?)\s*(?:\(?2\)?\.?\s*check|(?:s\.?s\.?\s+or\s+)?i\.?r\.?s\.?\s+identification)",
    re.IGNORECASE,
)
_CUSIP_RE = re.compile(
    r"cusip\s*(?:no\.?|number|#)?\s*(?:of\s+class\s+of\s+securities)?\s*[:.]?\s*"
    r"([0-9A-Z]{6}\s?[0-9A-Z]{2}\s?[0-9A-Z]?)",
    re.IGNORECASE,
)
_AMENDMENT_RE = re.compile(r"amendment\s+no\.?\s*:?\s*(\d{1,3})", re.IGNORECASE)
_ITEM4_RE = re.compile(
    r"item\s*4\s*[.:\-–—]?\s*(?:\(?\w\)?\s*)?purpose\s+of\s+(?:the\s+)?transactions?\s*[.:\-–—]?"
    r"(.*?)item\s*5\b",
    re.IGNORECASE | re.DOTALL,
)


def plain_text(raw: bytes) -> str:
    """A document's text, without markup, entities or runs of whitespace."""
    text = raw[:TEXT_MAX].decode("utf-8", errors="replace")
    if "<" in text:
        text = _STYLE_RE.sub(" ", text)
        text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", html.unescape(text))


def _plausible_shares(text: str) -> Decimal | None:
    """A share count: with thousands separators, at least four digits, or zero. Anything else
    after the label is more likely an item number ("See Item 5")."""
    digits = text.split(".")[0]
    if "," in digits or len(digits) >= 4 or digits.strip("0") == "":
        return _number(text)
    return None


def _cover_persons(text: str) -> list[StakePerson]:
    """One reporting person per "aggregate amount beneficially owned" row, with the percent row
    that follows it before the next person's cover page."""
    shares = list(_SHARES_RE.finditer(text))
    names = list(_NAME_RE.finditer(text))
    persons = []
    for i, match in enumerate(shares):
        end = shares[i + 1].start() if i + 1 < len(shares) else min(len(text), match.end() + 3000)
        pct = _PERCENT_RE.search(text, match.end(), end)
        before = [n for n in names if n.end() <= match.start()]
        name = _clean(before[-1].group(1)) if before else None
        persons.append(
            StakePerson(
                row_no=i + 1,
                name=name.strip(" .:-–—") or None if name else None,
                shares=_plausible_shares(match.group(1)),
                percent=_percent(pct.group(1)) if pct else None,
            )
        )
    return persons


def _main_document(submission: Submission) -> bytes:
    for doc in submission.documents:
        if doc.type.upper().startswith(("SC 13", "SCHEDULE 13")):
            return doc.text
    return submission.documents[0].text if submission.documents else b""


def _from_text(submission: Submission, base: dict) -> StakeFiling:
    text = plain_text(_main_document(submission))
    persons = _cover_persons(text)
    complete = [p for p in persons if p.shares is not None and p.percent is not None]
    found = [p for p in persons if p.shares is not None or p.percent is not None]
    if persons and len(complete) == len(persons):
        confidence = HIGH
    elif found:
        confidence = LOW
    else:
        confidence = NONE
    cusip = None
    for match in _CUSIP_RE.finditer(text[:50_000]):
        cusip = _cusip(match.group(1))
        if cusip:
            break
    amendment = _AMENDMENT_RE.search(text[:20_000]) if base["form_type"].endswith("/A") else None
    purpose = None
    if "13D" in base["form_type"]:
        item4 = _ITEM4_RE.search(text)
        if item4:
            purpose = _clean(item4.group(1))
            purpose = purpose[:PURPOSE_MAX] if purpose else None
    return StakeFiling(
        **base,
        method=TEXT,
        confidence=confidence,
        amendment_no=int(amendment.group(1)) if amendment else None,
        cusip=cusip,
        purpose=purpose,
        persons=persons,
    )


# --- both -------------------------------------------------------------------------------------


def parse_schedule13_submission(raw: bytes) -> StakeFiling:
    """Parse a Schedule 13D or 13G full submission (XML when it has one, else its text)."""
    submission = parse_submission(raw)
    header = submission.header
    if header.form_type not in FORMS_13DG:
        raise Schedule13ParseError(f"not a Schedule 13D or 13G: {header.form_type!r}")
    if not header.accession:
        raise Schedule13ParseError("no accession number in the header")
    issuer_cik, issuer_name = _header_party(header, "SUBJECT COMPANY")
    filer_cik, filer_name = _header_party(header, "FILED BY")
    sic, sic_description = _subject_sic(header)
    base = {
        "accession": header.accession,
        "form_type": header.form_type,
        "filed_date": header.filed_date,
        "accepted_at": header.accepted_at,
        "issuer_cik": issuer_cik,
        "issuer_name": issuer_name,
        "issuer_sic": sic,
        "issuer_sic_description": sic_description,
        "filer_cik": filer_cik,
        "filer_name": filer_name,
    }
    xml = next(
        (
            d.xml
            for d in submission.documents
            if d.xml is not None and b"edgarSubmission" in d.xml[:4096]
        ),
        None,
    )
    stake = _from_xml(xml, header, base) if xml is not None else _from_text(submission, base)
    if not stake.issuer_cik:
        raise Schedule13ParseError("no subject company")
    if stake.filed_date is None:
        raise Schedule13ParseError("no filing date in the header")
    return stake
