"""EDGAR conventions: accession numbers, URLs, index files and full-submission text files."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
ARCHIVES = "https://www.sec.gov/Archives"

_ACCESSION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")
_DOCUMENT_RE = re.compile(rb"<DOCUMENT>(.*?)</DOCUMENT>", re.DOTALL)
_TAG_LINE_RE = re.compile(rb"<(TYPE|SEQUENCE|FILENAME|DESCRIPTION)>([^\r\n<]*)")
_TEXT_RE = re.compile(rb"<TEXT>(.*?)</TEXT>", re.DOTALL)
_XML_RE = re.compile(rb"<XML>(.*?)</XML>", re.DOTALL)
_ACCEPTANCE_RE = re.compile(rb"<ACCEPTANCE-DATETIME>(\d{14})")
_HEADER_RE = re.compile(rb"<SEC-HEADER>(.*?)</SEC-HEADER>", re.DOTALL)
_SIC_RE = re.compile(r"\[(\d{3,4})\]\s*$")


def is_accession(value: str) -> bool:
    return bool(_ACCESSION_RE.match(value))


def normalize_cik(value: str | int) -> str:
    """CIKs are stored as 10-digit zero-padded strings."""
    digits = str(value).strip()
    if not digits.isdigit():
        raise ValueError(f"not a CIK: {value!r}")
    return digits.zfill(10)


def submission_url(cik: str | int, accession: str) -> str:
    """The full submission text file: SEC header plus every document of the filing."""
    return f"{ARCHIVES}/edgar/data/{int(cik)}/{accession}.txt"


def filing_index_url(cik: str | int, accession: str) -> str:
    """The human-readable filing index page on sec.gov (linked from the UI, UI-9)."""
    return f"{ARCHIVES}/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.htm"


def daily_index_url(day: date) -> str:
    quarter = (day.month - 1) // 3 + 1
    return f"{ARCHIVES}/edgar/daily-index/{day.year}/QTR{quarter}/master.{day:%Y%m%d}.idx"


@dataclass(frozen=True)
class IndexEntry:
    cik: str
    company_name: str
    form_type: str
    filed_date: date
    path: str

    @property
    def accession(self) -> str:
        return self.path.rsplit("/", 1)[-1].removesuffix(".txt")


def parse_master_index(text: str) -> list[IndexEntry]:
    """Parse an EDGAR ``master`` index (``CIK|Company Name|Form Type|Date Filed|File Name``)."""
    entries: list[IndexEntry] = []
    in_body = False
    for line in text.splitlines():
        if not in_body:
            in_body = line.startswith("-----")
            continue
        parts = line.split("|")
        if len(parts) != 5 or not parts[0].strip().isdigit():
            continue
        cik, name, form, filed, path = (p.strip() for p in parts)
        filed_date = (
            date(int(filed[:4]), int(filed[4:6]), int(filed[6:8]))
            if len(filed) == 8
            else date.fromisoformat(filed)
        )
        entries.append(IndexEntry(normalize_cik(cik), name, form, filed_date, path))
    return entries


@dataclass
class SubmissionDocument:
    type: str
    sequence: str | None
    filename: str | None
    description: str | None
    text: bytes
    xml: bytes | None


@dataclass
class SubmissionHeader:
    accession: str | None = None
    form_type: str | None = None
    period_of_report: date | None = None
    filed_date: date | None = None
    accepted_at: datetime | None = None
    #: Top-level sections (``ISSUER``, ``REPORTING-OWNER``, ``FILER``, ...) as lists of flat
    #: key/value dicts, one per occurrence.
    sections: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    def first(self, section: str, key: str) -> str | None:
        for block in self.sections.get(section, []):
            if key in block:
                return block[key]
        return None

    def issuer_sic(self) -> tuple[str | None, str | None]:
        raw = self.first("ISSUER", "STANDARD INDUSTRIAL CLASSIFICATION")
        if not raw:
            return None, None
        match = _SIC_RE.search(raw)
        code = match.group(1) if match else None
        description = _SIC_RE.sub("", raw).strip() or None
        return code, description


@dataclass
class Submission:
    header: SubmissionHeader
    documents: list[SubmissionDocument]

    def first_xml(self, root_tag: bytes) -> SubmissionDocument | None:
        for doc in self.documents:
            if doc.xml is not None and root_tag in doc.xml[:4096]:
                return doc
        return None


def _yyyymmdd(value: str | None) -> date | None:
    if not value or len(value.strip()) != 8 or not value.strip().isdigit():
        return None
    v = value.strip()
    return date(int(v[:4]), int(v[4:6]), int(v[6:8]))


def parse_acceptance(value: str) -> datetime:
    """EDGAR acceptance timestamps (``YYYYMMDDHHMMSS``) are US Eastern time."""
    return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=EASTERN)


def parse_header(raw: bytes) -> SubmissionHeader:
    header = SubmissionHeader()
    accepted = _ACCEPTANCE_RE.search(raw[:4096])
    if accepted:
        header.accepted_at = parse_acceptance(accepted.group(1).decode())
    match = _HEADER_RE.search(raw)
    body = (match.group(1) if match else raw[:20000]).decode("latin-1")
    section: str | None = None
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith("<"):
            continue
        indented = line[0] in " \t"
        key, sep, value = line.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if not indented:
            if value:
                if key == "ACCESSION NUMBER":
                    header.accession = value
                elif key == "CONFORMED SUBMISSION TYPE":
                    header.form_type = value
                elif key == "CONFORMED PERIOD OF REPORT":
                    header.period_of_report = _yyyymmdd(value)
                elif key == "FILED AS OF DATE":
                    header.filed_date = _yyyymmdd(value)
                section = None
            else:
                section = key
                header.sections.setdefault(section, []).append({})
        elif section and value:
            header.sections[section][-1].setdefault(key, value)
    return header


def parse_submission(raw: bytes) -> Submission:
    """Split an EDGAR full-submission text file into its header and documents."""
    documents: list[SubmissionDocument] = []
    for block in _DOCUMENT_RE.findall(raw):
        tags = {k.decode(): v.decode("latin-1").strip() for k, v in _TAG_LINE_RE.findall(block)}
        text_match = _TEXT_RE.search(block)
        text = text_match.group(1) if text_match else b""
        xml_match = _XML_RE.search(text)
        documents.append(
            SubmissionDocument(
                type=tags.get("TYPE", ""),
                sequence=tags.get("SEQUENCE"),
                filename=tags.get("FILENAME"),
                description=tags.get("DESCRIPTION"),
                text=text,
                xml=xml_match.group(1).strip() if xml_match else None,
            )
        )
    return Submission(header=parse_header(raw), documents=documents)
