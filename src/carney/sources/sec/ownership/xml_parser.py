"""Parse EDGAR ownership XML (Forms 3, 4, 5 and amendments) into ``OwnershipFiling`` (F4-1, F4-2)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from lxml import etree

from carney.sources.sec.edgar import normalize_cik, parse_submission
from carney.sources.sec.ownership.classify import classify
from carney.sources.sec.ownership.model import OwnershipFiling, OwnershipRow, ReportingOwner
from carney.xmlsafe import parse_xml, strip_namespaces

_WS_RE = re.compile(r"\s+")
_NO_TICKER = {"", "NONE", "N/A", "NA", "NULL", "-", "--"}


class OwnershipParseError(ValueError):
    pass


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    text = _WS_RE.sub(" ", text).strip()
    return text or None


def _node_text(el: etree._Element | None) -> str | None:
    """Text of an element, or of its ``<value>`` child when it has one (the usual EDGAR shape)."""
    if el is None:
        return None
    value = el.find("value")
    if value is not None:
        return _clean("".join(value.itertext()))
    return _clean("".join(el.itertext()))


def _text(parent: etree._Element | None, path: str) -> str | None:
    return None if parent is None else _node_text(parent.find(path))


def _bool(value: str | None) -> bool | None:
    if value is None:
        return None
    v = value.strip().lower()
    if v in {"1", "true", "y", "yes"}:
        return True
    if v in {"0", "false", "n", "no"}:
        return False
    return None


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _decimal(value: str | None) -> Decimal | None:
    if not value:
        return None
    cleaned = value.replace(",", "").replace("$", "").strip()
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _code(value: str | None, allowed: str) -> str | None:
    v = (value or "").strip().upper()[:1]
    return v if v and v in allowed else None


def _owner(el: etree._Element) -> ReportingOwner:
    cik = _text(el, "reportingOwnerId/rptOwnerCik")
    if not cik:
        raise OwnershipParseError("reporting owner without CIK")
    rel = el.find("reportingOwnerRelationship")
    return ReportingOwner(
        cik=normalize_cik(cik),
        name=_text(el, "reportingOwnerId/rptOwnerName") or "",
        is_director=bool(_bool(_text(rel, "isDirector"))),
        is_officer=bool(_bool(_text(rel, "isOfficer"))),
        is_ten_percent_owner=bool(_bool(_text(rel, "isTenPercentOwner"))),
        is_other=bool(_bool(_text(rel, "isOther"))),
        officer_title=_text(rel, "officerTitle"),
        other_text=_text(rel, "otherText"),
    )


def _row(el: etree._Element, seq: int, *, derivative: bool, holding: bool) -> OwnershipRow:
    footnote_ids: list[str] = []
    for ref in el.iter("footnoteId"):
        fid = (ref.get("id") or "").strip()
        if fid and fid not in footnote_ids:
            footnote_ids.append(fid)
    post = el.find("postTransactionAmounts")
    nature = el.find("ownershipNature")
    row = OwnershipRow(
        seq=seq,
        is_derivative=derivative,
        is_holding=holding,
        security_title=_text(el, "securityTitle"),
        shares_owned_after=_decimal(_text(post, "sharesOwnedFollowingTransaction")),
        value_owned_after=_decimal(_text(post, "valueOwnedFollowingTransaction")),
        direct_indirect=_code(_text(nature, "directOrIndirectOwnership"), "DI"),
        nature_of_ownership=_text(nature, "natureOfOwnership"),
        footnote_ids=footnote_ids,
    )
    if not holding:
        coding = el.find("transactionCoding")
        amounts = el.find("transactionAmounts")
        row.txn_date = _date(_text(el, "transactionDate"))
        row.deemed_execution_date = _date(_text(el, "deemedExecutionDate"))
        row.txn_form_type = _text(coding, "transactionFormType")
        row.txn_code = (_text(coding, "transactionCode") or "").upper() or None
        row.equity_swap = _bool(_text(coding, "equitySwapInvolved"))
        row.timeliness = _code(_text(el, "transactionTimeliness"), "EL")
        row.shares = _decimal(_text(amounts, "transactionShares"))
        row.price = _decimal(_text(amounts, "transactionPricePerShare"))
        row.acquired_disposed = _code(_text(amounts, "transactionAcquiredDisposedCode"), "AD")
    if derivative:
        row.conversion_price = _decimal(_text(el, "conversionOrExercisePrice"))
        row.exercise_date = _date(_text(el, "exerciseDate"))
        row.expiration_date = _date(_text(el, "expirationDate"))
        row.underlying_title = _text(el, "underlyingSecurity/underlyingSecurityTitle")
        row.underlying_shares = _decimal(_text(el, "underlyingSecurity/underlyingSecurityShares"))
    return row


_TABLES = (
    ("nonDerivativeTable", False, "nonDerivativeTransaction", "nonDerivativeHolding"),
    ("derivativeTable", True, "derivativeTransaction", "derivativeHolding"),
)


def parse_ownership_xml(xml: bytes, *, accession: str) -> OwnershipFiling:
    """Parse one ``<ownershipDocument>``. Dates of filing/acceptance come from the submission."""
    root = strip_namespaces(parse_xml(xml))
    if root.tag != "ownershipDocument":
        raise OwnershipParseError(f"root element is <{root.tag}>, not <ownershipDocument>")
    form_type = _text(root, "documentType")
    if not form_type:
        raise OwnershipParseError("missing documentType")
    issuer_cik = _text(root, "issuer/issuerCik")
    if not issuer_cik:
        raise OwnershipParseError("missing issuerCik")
    ticker = (_text(root, "issuer/issuerTradingSymbol") or "").upper()

    rows: list[OwnershipRow] = []
    seq = 0
    for table_tag, derivative, txn_tag, holding_tag in _TABLES:
        table = root.find(table_tag)
        if table is None:
            continue
        for el in table:
            if el.tag not in (txn_tag, holding_tag):
                continue
            rows.append(_row(el, seq, derivative=derivative, holding=el.tag == holding_tag))
            seq += 1

    footnotes: dict[str, str] = {}
    for fn in root.iterfind("footnotes/footnote"):
        fid = (fn.get("id") or "").strip()
        text = _clean("".join(fn.itertext()))
        if fid and text:
            footnotes[fid] = text

    owners = [_owner(el) for el in root.iterfind("reportingOwner")]
    if not owners:
        raise OwnershipParseError("no reporting owner")

    filing = OwnershipFiling(
        accession=accession,
        form_type=form_type.upper(),
        issuer_cik=normalize_cik(issuer_cik),
        issuer_name=_text(root, "issuer/issuerName") or "",
        issuer_ticker=None if ticker in _NO_TICKER else ticker,
        period_of_report=_date(_text(root, "periodOfReport")),
        date_of_orig_sub=_date(_text(root, "dateOfOriginalSubmission")),
        owners=owners,
        rows=rows,
        footnotes=footnotes,
        remarks=_text(root, "remarks"),
        aff10b5one=_bool(_text(root, "aff10b5One")),
        not_subject_to_section16=_bool(_text(root, "notSubjectToSection16")),
        no_securities_owned=_bool(_text(root, "noSecuritiesOwned")),
        schema_version=_text(root, "schemaVersion"),
        dataset="edgar",
    )
    return classify(filing)


def parse_ownership_submission(raw: bytes) -> OwnershipFiling:
    """Parse an EDGAR full-submission text file holding a Form 3, 4 or 5."""
    submission = parse_submission(raw)
    header = submission.header
    if not header.accession:
        raise OwnershipParseError("submission header has no accession number")
    doc = submission.first_xml(b"<ownershipDocument")
    if doc is None or doc.xml is None:
        raise OwnershipParseError("submission contains no ownership XML document")
    filing = parse_ownership_xml(doc.xml, accession=header.accession)
    filing.filed_date = header.filed_date
    filing.accepted_at = header.accepted_at
    filing.period_of_report = filing.period_of_report or header.period_of_report
    filing.issuer_sic, filing.issuer_sic_description = header.issuer_sic()
    return filing
