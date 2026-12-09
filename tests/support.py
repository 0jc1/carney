"""Helpers shared by tests: fixture paths and builders for synthetic SEC data."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import Engine, text

from carney.net.openfigi import OpenFigiClient
from carney.sources.sec.ownership.classify import classify
from carney.sources.sec.ownership.model import OwnershipFiling, OwnershipRow, ReportingOwner

FIXTURES = Path(__file__).parent / "fixtures"
SEC_FIXTURES = FIXTURES / "sec"
SUBMISSIONS = SEC_FIXTURES / "submissions"
DATASET_SUBSET = SEC_FIXTURES / "2024q4_form345_subset.zip"
#: Real 13F filings: data set subsets from before and after values went to dollars (2023), and
#: full submissions of some of the same filings.
FORM13F = SEC_FIXTURES / "form13f"
FORM13F_2022 = FORM13F / "2022q4_form13f_subset.zip"
FORM13F_2026 = FORM13F / "01jun2026-31aug2026_form13f_subset.zip"
SCHEDULE13 = SEC_FIXTURES / "schedule13"
FORM144 = SEC_FIXTURES / "form144"
VALID_UA = "carney-tests tests@carney.invalid"


def submission(accession: str) -> bytes:
    return (SUBMISSIONS / f"{accession}.txt").read_bytes()


def submission_accessions() -> list[str]:
    return sorted(p.stem for p in SUBMISSIONS.glob("*.txt"))


def form13f_submission(accession: str) -> bytes:
    return (FORM13F / f"{accession}.txt").read_bytes()


def form13f_submission_accessions() -> list[str]:
    return sorted(p.stem for p in FORM13F.glob("*.txt"))


def schedule13_submission(accession: str) -> bytes:
    return (SCHEDULE13 / f"{accession}.txt").read_bytes()


def schedule13_accessions() -> list[str]:
    return sorted(p.stem for p in SCHEDULE13.glob("*.txt"))


def form144_submission(accession: str) -> bytes:
    return (FORM144 / f"{accession}.txt").read_bytes()


def form144_accessions() -> list[str]:
    return sorted(p.stem for p in FORM144.glob("*.txt"))


def make_filing(
    accession: str,
    *,
    form_type: str = "4",
    issuer_cik: str = "0000000001",
    issuer_name: str = "Test Co",
    ticker: str | None = "TST",
    owners: tuple[str, ...] = ("0000000101",),
    owner_name: str = "Doe Jane",
    director: bool = False,
    filed: date = date(2024, 11, 15),
    orig: date | None = None,
    codes: tuple[str, ...] = ("P",),
    shares: str = "100",
    price: str = "10",
    dataset: str = "edgar",
    footnotes: dict[str, str] | None = None,
    aff10b5one: bool | None = None,
) -> OwnershipFiling:
    """A small, classified filing: one non-derivative transaction per code."""
    rows = [
        OwnershipRow(
            seq=i,
            is_derivative=False,
            is_holding=False,
            security_title="Common Stock",
            txn_date=filed,
            txn_code=code,
            shares=Decimal(shares),
            price=Decimal(price),
            acquired_disposed="D" if code in {"S", "F", "G"} else "A",
            shares_owned_after=Decimal(1000),
            direct_indirect="D",
        )
        for i, code in enumerate(codes)
    ]
    filing = OwnershipFiling(
        accession=accession,
        form_type=form_type,
        issuer_cik=issuer_cik,
        issuer_name=issuer_name,
        issuer_ticker=ticker,
        period_of_report=filed,
        filed_date=filed,
        date_of_orig_sub=orig,
        owners=[
            ReportingOwner(
                cik=cik,
                name=f"{owner_name} {i}" if i else owner_name,
                is_director=director,
                is_officer=not director,
            )
            for i, cik in enumerate(owners)
        ],
        rows=rows,
        footnotes=footnotes or {},
        aff10b5one=aff10b5one,
        dataset=dataset,
    )
    return classify(filing)


def write_tsv(rows: list[dict[str, str]], columns: list[str]) -> bytes:
    """Serialize rows the way the SEC's data sets do: tabs, with CSV quoting where needed."""
    out = io.StringIO()
    writer = csv.DictWriter(
        out, fieldnames=columns, delimiter="\t", quotechar='"', lineterminator="\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return out.getvalue().encode()


def write_dataset_zip(
    path: Path, tables: dict[str, tuple[list[str], list[dict[str, str]]]]
) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, (columns, rows) in tables.items():
            zf.writestr(name, write_tsv(rows, columns))
    return path


def _records(data: bytes) -> list[bytes]:
    """Split TSV bytes into records, keeping newlines inside quoted fields."""
    out: list[bytes] = []
    current = b""
    for line in data.splitlines(keepends=True):
        current += line
        if current.count(b'"') % 2 == 0:
            out.append(current)
            current = b""
    if current:
        out.append(current)
    return out


def dataset_without(accessions: set[str], path: Path = DATASET_SUBSET) -> bytes:
    """A fixture data set zip (the Form 3/4/5 one by default) minus some filings."""
    out = io.BytesIO()
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(out, "w") as dst:
        for name in src.namelist():
            header, *rows = _records(src.read(name))
            kept = [r for r in rows if r.split(b"\t", 1)[0].decode() not in accessions]
            dst.writestr(name, b"".join([header, *kept]))
    return out.getvalue()


def truncate_all(engine: Engine) -> None:
    """Empty every carney table and the job queue."""
    from carney.db.base import Base

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        conn.execute(text("DELETE FROM procrastinate_jobs"))


class _NoLimit:
    def acquire(self) -> None:
        pass

    def penalize(self, seconds: float) -> None:
        pass


class FakeFigi:
    """OpenFIGI's mapping API: listings by CUSIP; any other CUSIP is not found."""

    def __init__(self, answers: dict[str, list[dict]] | None = None) -> None:
        self.answers = answers or {}
        #: CUSIPs of each request, in order.
        self.requests: list[list[str]] = []
        self.headers: list[httpx.Headers] = []
        self.id_types: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        jobs = json.loads(request.content)
        self.requests.append([job["idValue"] for job in jobs])
        self.id_types.extend(job["idType"] for job in jobs)
        self.headers.append(request.headers)
        return httpx.Response(
            200,
            json=[
                {"data": self.answers[job["idValue"]]}
                if self.answers.get(job["idValue"])
                else {"warning": "No identifier found."}
                for job in jobs
            ],
        )

    def client(self, api_key: str | None = None) -> OpenFigiClient:
        return OpenFigiClient(
            _NoLimit(), api_key=api_key, transport=httpx.MockTransport(self), sleep=lambda s: None
        )


def figi_listing(ticker: str, exch: str = "US", *, sector: str = "Equity", **extra) -> dict:
    """One OpenFIGI listing, as the mapping API returns it."""
    return {
        "figi": f"BBG{abs(hash((ticker, exch))) % 10**9:09d}",
        "name": extra.pop("name", f"{ticker} INC"),
        "ticker": ticker,
        "exchCode": exch,
        "compositeFIGI": "BBG000000001",
        "shareClassFIGI": "BBG000000002",
        "securityType": extra.pop("security_type", "Common Stock"),
        "marketSector": sector,
        "securityType2": extra.pop("security_type2", "Common Stock"),
        **extra,
    }


CONGRESS_FIXTURES = FIXTURES / "congress"
MEMBERS_FIXTURES = CONGRESS_FIXTURES / "members"
MEMBERS_URL = "https://members.test"


class FakeSite:
    """A web site for ``CongressClient``: routes by URL (bytes, an HTTP status, or a callable
    taking the request); anything else is a 404. Records every request."""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes: dict = dict(routes or {})
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        route = self.routes.get(url)
        if route is None:
            route = self.routes.get(url.split("?", 1)[0])
        if callable(route):
            route = route(request)
        if isinstance(route, httpx.Response):
            return route
        if isinstance(route, int):
            return httpx.Response(route)
        if route is None:
            return httpx.Response(404)
        return httpx.Response(200, content=route)

    def client(self):
        from carney.net.congress import CongressClient

        return CongressClient(
            _NoLimit(), transport=httpx.MockTransport(self), max_attempts=1, sleep=lambda s: None
        )

    def urls(self) -> list[str]:
        return [str(r.url) for r in self.requests]


def members_site() -> FakeSite:
    """congress-legislators' four files, from the fixture subsets (real data, trimmed)."""
    return FakeSite(
        {f"{MEMBERS_URL}/{p.name}": p.read_bytes() for p in MEMBERS_FIXTURES.glob("*.json")}
    )
