"""SEC Form 13F Data Sets (DS-2): every 13F filing made in a period, as tab-separated files,
used for the 2020+ backfill (ING-9, 13F-1).

Files up to 2023 cover a calendar quarter of filing dates (``2023q4_form13f.zip``); from 2024
they cover date windows named by their first and last filing day
(``01jun2026-31aug2026_form13f.zip``). Both dates are read from the name.

The information table (``INFOTABLE.tsv``) holds millions of rows, so it is streamed: a filing's
rows are contiguous in practice and are yielded as soon as the next filing's start. Within a
filing the file is not in document order, so rows are sorted by ``INFOTABLE_SK``. Filings
without rows (notices) are yielded at the end.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from carney.sources.sec.edgar import normalize_cik
from carney.sources.sec.form13f.model import (
    DATASET,
    FORMS_13F,
    Form13F,
    amendment_type,
    clean_text,
    make_holding,
    manager_ref,
    parse_bool,
    parse_int,
    report_type,
)

DATASETS_PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
#: Refuse zip members that would inflate beyond this (NF-S4).
MAX_MEMBER_BYTES = 4 * 1024**3

_MONTHS = {
    m: i
    for i, m in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}
_LINK_RE = re.compile(
    r'href="(?P<path>/files/[^"]*?/(?P<label>\d{4}q[1-4]|\d{2}[a-z]{3}\d{4}-\d{2}[a-z]{3}\d{4})'
    r'_form13f\.zip)"',
    re.IGNORECASE,
)
_QUARTER_RE = re.compile(r"^(\d{4})q([1-4])$", re.IGNORECASE)
_DAY_RE = re.compile(r"^(\d{2})([a-z]{3})(\d{4})$", re.IGNORECASE)


class DatasetError(ValueError):
    pass


@dataclass(frozen=True, order=True)
class DatasetRef:
    """One data set zip: the filing dates it covers, [start, end]."""

    start: date
    end: date
    label: str
    url: str


def _day(text: str) -> date | None:
    m = _DAY_RE.match(text)
    if not m or m[2].upper() not in _MONTHS:
        return None
    try:
        return date(int(m[3]), _MONTHS[m[2].upper()], int(m[1]))
    except ValueError:
        return None


def dataset_period(label: str) -> tuple[date, date] | None:
    """The filing dates a data set covers, from its name: ``2022q4`` or ``01jun2026-31aug2026``."""
    m = _QUARTER_RE.match(label)
    if m:
        year, quarter = int(m[1]), int(m[2])
        start = date(year, 3 * quarter - 2, 1)
        end = (
            date(year, 12, 31)
            if quarter == 4
            else date.fromordinal(date(year, 3 * quarter + 1, 1).toordinal() - 1)
        )
        return start, end
    first, _, last = label.partition("-")
    start, end = _day(first), _day(last)
    if start is None or end is None or end < start:
        return None
    return start, end


def list_datasets(page_html: str) -> list[DatasetRef]:
    """Data set zips linked from the SEC's listing page, oldest first."""
    refs: dict[str, DatasetRef] = {}
    for m in _LINK_RE.finditer(page_html):
        label = m["label"].lower()
        period = dataset_period(label)
        if period is None:
            continue
        refs.setdefault(
            label, DatasetRef(period[0], period[1], label, "https://www.sec.gov" + m["path"])
        )
    return sorted(refs.values())


def _date(value: str | None) -> date | None:
    """Data set dates look like ``31-OCT-2022``."""
    parts = (value or "").strip().split("-")
    if len(parts) != 3 or parts[1].upper() not in _MONTHS:
        return None
    try:
        return date(int(parts[2]), _MONTHS[parts[1].upper()], int(parts[0]))
    except ValueError:
        return None


def _unquote(fieldvalue: str) -> str:
    if len(fieldvalue) >= 2 and fieldvalue[0] == '"' and fieldvalue[-1] == '"':
        return fieldvalue[1:-1].replace('""', '"')
    return fieldvalue


@dataclass
class ReadStats:
    filings: int = 0
    rows: int = 0
    #: Lines with the wrong number of fields.
    malformed_lines: int = 0
    #: Rows whose accession has no submission record.
    orphan_rows: int = 0
    #: Submissions without a usable CIK, form type, filing date or period.
    bad_submissions: int = 0
    #: Filings whose rows were not contiguous in the file (yielded in more than one part).
    split_filings: int = 0
    skipped_forms: dict[str, int] = field(default_factory=dict)


class DatasetReader:
    """Reads one data set zip. ``filings()`` streams; ``stats`` fills in as it goes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.stats = ReadStats()

    def _rows(
        self, zf: zipfile.ZipFile, members: dict[str, str], name: str
    ) -> Iterator[dict[str, str]]:
        for header, values in self._lines(zf, members, name):
            yield dict(zip(header, values, strict=True))

    def _lines(
        self, zf: zipfile.ZipFile, members: dict[str, str], name: str
    ) -> Iterator[tuple[list[str], list[str]]]:
        member = members.get(name)
        if member is None:
            return
        if zf.getinfo(member).file_size > MAX_MEMBER_BYTES:
            raise DatasetError(f"{name} would expand to {zf.getinfo(member).file_size} bytes")
        with zf.open(member) as raw:
            text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
            header = [h.strip().upper() for h in text.readline().rstrip("\r\n").split("\t")]
            for line in text:
                values = line.rstrip("\r\n").split("\t")
                if len(values) != len(header):
                    if line.strip():
                        self.stats.malformed_lines += 1
                    continue
                yield header, [_unquote(v) for v in values]

    def filings(self) -> Iterator[Form13F]:
        with zipfile.ZipFile(self.path) as zf:
            members = {n.rsplit("/", 1)[-1].upper(): n for n in zf.namelist()}
            if "SUBMISSION.TSV" not in members or "INFOTABLE.TSV" not in members:
                raise DatasetError(f"{self.path.name} lacks SUBMISSION.tsv or INFOTABLE.tsv")
            headers = self._headers(zf, members)
            yielded: dict[str, int] = {}
            accession: str | None = None
            buffer: list[list[str]] = []
            positions = {name: i for i, name in enumerate(headers)}
            acc_at = positions["ACCESSION_NUMBER"]
            for _, values in self._lines(zf, members, "INFOTABLE.TSV"):
                if values[acc_at] != accession:
                    if accession is not None:
                        yield from self._finish(accession, buffer, positions, yielded)
                    accession, buffer = values[acc_at], []
                buffer.append(values)
            if accession is not None:
                yield from self._finish(accession, buffer, positions, yielded)
            for acc in sorted(self._submissions):
                if acc not in yielded:
                    filing = self._filing(acc)
                    if filing is not None:
                        self.stats.filings += 1
                        yield filing

    def _headers(self, zf: zipfile.ZipFile, members: dict[str, str]) -> list[str]:
        """Read the small tables into memory; returns the INFOTABLE header."""
        self._submissions = {
            r["ACCESSION_NUMBER"]: r for r in self._rows(zf, members, "SUBMISSION.TSV")
        }
        self._cover = {r["ACCESSION_NUMBER"]: r for r in self._rows(zf, members, "COVERPAGE.TSV")}
        self._summary = {
            r["ACCESSION_NUMBER"]: r for r in self._rows(zf, members, "SUMMARYPAGE.TSV")
        }
        self._others: dict[str, list[dict]] = defaultdict(list)
        for r in sorted(
            self._rows(zf, members, "OTHERMANAGER.TSV"),
            key=lambda r: parse_int(r.get("OTHERMANAGER_SK"))[0] or 0,
        ):
            ref = manager_ref(
                cik=r.get("CIK"), file_number=r.get("FORM13FFILENUMBER"), name=r.get("NAME")
            )
            if ref:
                self._others[r["ACCESSION_NUMBER"]].append(ref)
        self._included: dict[str, list[dict]] = defaultdict(list)
        for r in self._rows(zf, members, "OTHERMANAGER2.TSV"):
            ref = manager_ref(
                seq=r.get("SEQUENCENUMBER"),
                cik=r.get("CIK"),
                file_number=r.get("FORM13FFILENUMBER"),
                name=r.get("NAME"),
            )
            if ref:
                self._included[r["ACCESSION_NUMBER"]].append(ref)
        for refs in self._included.values():
            refs.sort(key=lambda ref: ref.get("seq", 0))
        with zf.open(members["INFOTABLE.TSV"]) as raw:
            first = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="").readline()
        return [h.strip().upper() for h in first.rstrip("\r\n").split("\t")]

    def _finish(
        self,
        accession: str,
        buffer: list[list[str]],
        positions: dict[str, int],
        yielded: dict[str, int],
    ) -> Iterator[Form13F]:
        filing = self._filing(accession)
        if filing is None:
            self.stats.orphan_rows += len(buffer)
            return
        sk = positions.get("INFOTABLE_SK")
        if sk is not None:
            buffer.sort(key=lambda values: parse_int(values[sk])[0] or 0)
        offset = yielded.get(accession, 0)
        if offset:
            filing.continuation = True
            self.stats.split_filings += 1
        else:
            self.stats.filings += 1

        def col(values: list[str], name: str) -> str | None:
            i = positions.get(name)
            return values[i] if i is not None else None

        filing.holdings = [
            make_holding(
                offset + i,
                name=col(v, "NAMEOFISSUER"),
                title_of_class=col(v, "TITLEOFCLASS"),
                cusip=col(v, "CUSIP"),
                figi=col(v, "FIGI"),
                value=col(v, "VALUE"),
                amount=col(v, "SSHPRNAMT"),
                amount_type=col(v, "SSHPRNAMTTYPE"),
                put_call=col(v, "PUTCALL"),
                discretion=col(v, "INVESTMENTDISCRETION"),
                other_managers=col(v, "OTHERMANAGER"),
                voting_sole=col(v, "VOTING_AUTH_SOLE"),
                voting_shared=col(v, "VOTING_AUTH_SHARED"),
                voting_none=col(v, "VOTING_AUTH_NONE"),
            )
            for i, v in enumerate(buffer, 1)
        ]
        yielded[accession] = offset + len(buffer)
        self.stats.rows += len(buffer)
        yield filing

    def _filing(self, accession: str) -> Form13F | None:
        s = self._submissions.get(accession)
        if s is None:
            return None
        form_type = (clean_text(s.get("SUBMISSIONTYPE")) or "").upper()
        if form_type not in FORMS_13F:
            self.stats.skipped_forms[form_type] = self.stats.skipped_forms.get(form_type, 0) + 1
            return None
        c = self._cover.get(accession, {})
        m = self._summary.get(accession, {})
        cik = (s.get("CIK") or "").strip()
        filed = _date(s.get("FILING_DATE"))
        period = _date(s.get("PERIODOFREPORT")) or _date(c.get("REPORTCALENDARORQUARTER"))
        if not cik.isdigit() or filed is None or period is None:
            self.stats.bad_submissions += 1
            return None
        return Form13F(
            accession=accession,
            form_type=form_type,
            manager_cik=normalize_cik(cik),
            manager_name=clean_text(c.get("FILINGMANAGER_NAME")) or normalize_cik(cik),
            period_of_report=period,
            filed_date=filed,
            report_type=report_type(c.get("REPORTTYPE"), form_type),
            amendment_no=parse_int(c.get("AMENDMENTNO"))[0],
            amendment_type=amendment_type(c.get("AMENDMENTTYPE")),
            entry_total=parse_int(m.get("TABLEENTRYTOTAL"))[0],
            value_total=parse_int(m.get("TABLEVALUETOTAL"))[0],
            confidential_omitted=parse_bool(m.get("ISCONFIDENTIALOMITTED")),
            other_included_count=parse_int(m.get("OTHERINCLUDEDMANAGERSCOUNT"))[0],
            included_managers=self._included.get(accession, []),
            other_managers=self._others.get(accession, []),
            file_number=clean_text(c.get("FORM13FFILENUMBER")),
            crd_number=clean_text(c.get("CRDNUMBER")),
            sec_file_number=clean_text(c.get("SECFILENUMBER")),
            dataset=DATASET,
        )
