"""Read Form 144 notices from an EDGAR full submission (144-1).

The notice's XML names the issuer, the person for whose account the securities are to be sold
and their relationship to the issuer, then one line per class to be sold (broker, number of
shares, aggregate market value, shares outstanding, approximate sale date, exchange), the
securities' acquisition, sales in the past three months and any 10b5-1 plan adoption date. The
seller's CIK comes from the header's REPORTING-OWNER section (else the XML's filer).
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from carney.sources.sec.edgar import _SIC_RE, SubmissionHeader, normalize_cik, parse_submission
from carney.sources.sec.form144.model import FORMS_144, Notice144, SaleLine
from carney.xmlsafe import parse_xml, strip_namespaces

_WS_RE = re.compile(r"[\s\xa0]+")


class Form144ParseError(ValueError):
    pass


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = _WS_RE.sub(" ", value).strip()
    return value or None


def _text(el: etree._Element | None, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    return None if found is None else _clean("".join(found.itertext()))


def _number(value: str | None) -> Decimal | None:
    if not value:
        return None
    cleaned = value.replace(",", "").replace("$", "").strip()
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def _us_date(value: str | None) -> date | None:
    """MM/DD/YYYY, as the notices give dates."""
    if not value:
        return None
    try:
        month, day, year = (int(part) for part in value.strip().split("/"))
        return date(year, month, day)
    except ValueError:
        return None


def _header_party(header: SubmissionHeader, section: str) -> tuple[str | None, str | None]:
    cik = header.first(section, "CENTRAL INDEX KEY")
    name = header.first(section, "COMPANY CONFORMED NAME")
    return (normalize_cik(cik) if cik else None), name


def parse_form144_submission(raw: bytes) -> Notice144:
    submission = parse_submission(raw)
    header = submission.header
    if header.form_type not in FORMS_144:
        raise Form144ParseError(f"not a Form 144: {header.form_type!r}")
    if not header.accession:
        raise Form144ParseError("no accession number in the header")
    if header.filed_date is None:
        raise Form144ParseError("no filing date in the header")
    xml = next(
        (
            d.xml
            for d in submission.documents
            if d.xml is not None and b"edgarSubmission" in d.xml[:4096]
        ),
        None,
    )
    if xml is None:
        raise Form144ParseError("no Form 144 XML (a paper notice?)")
    root = strip_namespaces(parse_xml(xml))
    form = root.find("formData")
    if form is None:
        raise Form144ParseError("no formData in the notice's XML")
    issuer = form.find("issuerInfo")
    subject_cik, subject_name = _header_party(header, "SUBJECT COMPANY")
    issuer_cik = _text(issuer, "issuerCik") or _text(issuer, "issuerCIK")
    owner_cik, owner_name = _header_party(header, "REPORTING-OWNER")
    filer_cik = _text(root, "headerData/filerInfo/filer/filerCredentials/cik")
    sic_raw = header.first("SUBJECT COMPANY", "STANDARD INDUSTRIAL CLASSIFICATION")
    sic_match = _SIC_RE.search(sic_raw) if sic_raw else None

    lines = [
        SaleLine(
            class_title=_text(el, "securitiesClassTitle"),
            broker=_text(el, "brokerOrMarketmakerDetails/name"),
            shares=_number(_text(el, "noOfUnitsSold")),
            value=_number(_text(el, "aggregateMarketValue")),
            outstanding=_number(_text(el, "noOfUnitsOutstanding")),
            approx_sale_date=_us_date(_text(el, "approxSaleDate")),
            exchange=_text(el, "securitiesExchangeName"),
        )
        for el in form.iterfind("securitiesInformation")
    ]
    sold = [
        {
            "seller": _text(el, "sellerDetails/name"),
            "class": _text(el, "securitiesClassTitle"),
            "date": (d.isoformat() if (d := _us_date(_text(el, "saleDate"))) else None),
            "shares": (str(n) if (n := _number(_text(el, "amountOfSecuritiesSold"))) else None),
            "proceeds": (str(n) if (n := _number(_text(el, "grossProceeds"))) else None),
        }
        for el in form.iterfind("securitiesSoldInPast3Months")
    ]
    plans = [
        d
        for d in (
            _us_date(_clean("".join(e.itertext()))) for e in form.iterfind(".//planAdoptionDate")
        )
        if d is not None
    ]
    cik = normalize_cik(issuer_cik) if issuer_cik else subject_cik
    if not cik:
        raise Form144ParseError("no issuer")
    return Notice144(
        accession=header.accession,
        form_type=header.form_type,
        filed_date=header.filed_date,
        accepted_at=header.accepted_at,
        issuer_cik=cik,
        issuer_name=_text(issuer, "issuerName") or subject_name,
        seller_name=_text(issuer, "nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold"),
        seller_cik=owner_cik or (normalize_cik(filer_cik) if filer_cik else None),
        seller_filer_name=owner_name,
        relationships=[
            r
            for r in (
                _clean("".join(e.itertext())) for e in form.iterfind(".//relationshipToIssuer")
            )
            if r
        ],
        lines=lines,
        sold_past_3_months=sold,
        plan_adoption_dates=plans,
        notice_date=_us_date(_text(form, "noticeSignature/noticeDate")),
        previous_accession=_text(root, ".//previousAccessionNumber"),
        issuer_sic=sic_match.group(1) if sic_match else None,
        issuer_sic_description=(_SIC_RE.sub("", sic_raw).strip() or None) if sic_raw else None,
    )
