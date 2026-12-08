"""Parse an EDGAR 13F full submission into ``Form13F`` (13F-1, per-filing ingestion).

The primary document (``edgarSubmission``) carries the cover and summary pages; the information
table is a separate document of type INFORMATION TABLE, streamed element by element so a table
of tens of thousands of rows never becomes one tree. Namespaces and prefixes vary between filing
agents, so elements are matched by local name.
"""

from __future__ import annotations

from datetime import date

from lxml import etree

from carney.sources.sec.edgar import Submission, normalize_cik, parse_submission
from carney.sources.sec.form13f.model import (
    FORMS_13F,
    Form13F,
    HoldingRow,
    amendment_type,
    clean_text,
    make_holding,
    manager_ref,
    parse_bool,
    parse_int,
    report_type,
)
from carney.xmlsafe import iter_elements, local_name, parse_xml, strip_namespaces


class Form13FParseError(ValueError):
    pass


def _find(parent: etree._Element | None, path: str) -> etree._Element | None:
    return None if parent is None else parent.find(path)


def _text(parent: etree._Element | None, path: str) -> str | None:
    el = _find(parent, path)
    return None if el is None else clean_text("".join(el.itertext()))


def _date(value: str | None) -> date | None:
    """Cover page dates look like ``06-30-2026`` (MM-DD-YYYY)."""
    parts = (value or "").strip().split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    try:
        return date(int(parts[2]), int(parts[0]), int(parts[1]))
    except ValueError:
        return None


def _other_managers(parent: etree._Element | None) -> list[dict]:
    refs = []
    for el in [] if parent is None else parent.iter("otherManager"):
        ref = manager_ref(
            cik=_text(el, "cik"), file_number=_text(el, "form13FFileNumber"), name=_text(el, "name")
        )
        if ref:
            refs.append(ref)
    return refs


def _included_managers(parent: etree._Element | None) -> list[dict]:
    refs = []
    for el in [] if parent is None else parent.iter("otherManager2"):
        manager = _find(el, "otherManager")
        ref = manager_ref(
            seq=_text(el, "sequenceNumber"),
            cik=_text(manager, "cik"),
            file_number=_text(manager, "form13FFileNumber"),
            name=_text(manager, "name"),
        )
        if ref:
            refs.append(ref)
    return sorted(refs, key=lambda ref: ref.get("seq", 0))


def _holding(row_no: int, el: etree._Element) -> HoldingRow:
    amount = _find(el, "shrsOrPrnAmt")
    voting = _find(el, "votingAuthority")
    return make_holding(
        row_no,
        name=_text(el, "nameOfIssuer"),
        title_of_class=_text(el, "titleOfClass"),
        cusip=_text(el, "cusip"),
        figi=_text(el, "figi"),
        value=_text(el, "value"),
        amount=_text(amount, "sshPrnamt"),
        amount_type=_text(amount, "sshPrnamtType"),
        put_call=_text(el, "putCall"),
        discretion=_text(el, "investmentDiscretion"),
        other_managers=_text(el, "otherManager"),
        voting_sole=_text(voting, "Sole"),
        voting_shared=_text(voting, "Shared"),
        voting_none=_text(voting, "None"),
    )


def _information_tables(submission: Submission) -> list[bytes]:
    tables = []
    for doc in submission.documents:
        if doc.xml is not None and doc.type.upper().startswith("INFORMATION TABLE"):
            tables.append(doc.xml)
    return tables


def parse_13f_submission(raw: bytes) -> Form13F:
    """Parse a full submission text file of a 13F-HR, 13F-NT or amendment."""
    submission = parse_submission(raw)
    header = submission.header
    if not header.accession or not header.form_type or header.filed_date is None:
        raise Form13FParseError("submission header lacks accession, form type or filing date")
    form_type = header.form_type.upper()
    if form_type not in FORMS_13F:
        raise Form13FParseError(f"{header.accession}: not a 13F form ({form_type})")
    primary = next(
        (
            doc
            for doc in submission.documents
            if doc.xml is not None and b"edgarSubmission" in doc.xml[:4096]
        ),
        None,
    )
    if primary is None:
        raise Form13FParseError(f"{header.accession}: no edgarSubmission document")
    root = strip_namespaces(parse_xml(primary.xml))
    if local_name(root.tag) != "edgarSubmission":
        raise Form13FParseError(f"{header.accession}: primary document root is {root.tag}")
    form = _find(root, "formData")
    cover = _find(form, "coverPage")
    summary = _find(form, "summaryPage")

    cik = header.first("FILER", "CENTRAL INDEX KEY") or _text(
        root, "headerData/filerInfo/filer/credentials/cik"
    )
    if not cik or not cik.strip().isdigit():
        raise Form13FParseError(f"{header.accession}: no filer CIK")
    period = header.period_of_report or _date(_text(cover, "reportCalendarOrQuarter"))
    if period is None:
        raise Form13FParseError(f"{header.accession}: no period of report")
    conformed = clean_text(header.first("FILER", "COMPANY CONFORMED NAME"))

    filing = Form13F(
        accession=header.accession,
        form_type=form_type,
        manager_cik=normalize_cik(cik.strip()),
        manager_name=conformed or _text(cover, "filingManager/name") or normalize_cik(cik.strip()),
        name_is_conformed=conformed is not None,
        period_of_report=period,
        filed_date=header.filed_date,
        accepted_at=header.accepted_at,
        report_type=report_type(_text(cover, "reportType"), form_type),
        amendment_no=parse_int(_text(cover, "amendmentNo"))[0],
        amendment_type=amendment_type(_text(cover, "amendmentInfo/amendmentType")),
        entry_total=parse_int(_text(summary, "tableEntryTotal"))[0],
        value_total=parse_int(_text(summary, "tableValueTotal"))[0],
        confidential_omitted=parse_bool(_text(summary, "isConfidentialOmitted")),
        other_included_count=parse_int(_text(summary, "otherIncludedManagersCount"))[0],
        included_managers=_included_managers(_find(summary, "otherManagers2Info")),
        other_managers=_other_managers(_find(cover, "otherManagersInfo")),
        file_number=_text(cover, "form13FFileNumber"),
        crd_number=_text(cover, "crdNumber"),
        sec_file_number=_text(cover, "secFileNumber"),
        dataset="edgar",
    )
    row_no = 0
    for table in _information_tables(submission):
        for el in iter_elements(table, "infoTable"):
            row_no += 1
            filing.holdings.append(_holding(row_no, el))
    return filing
