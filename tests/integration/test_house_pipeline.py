"""House PTRs end to end against a fake House site (CG-1 to CG-4, CG-6, CG-8, ING-5, ING-6)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from carney.db.models import (
    CongressAssetMap,
    CongressAssetOverride,
    CongressDocument,
    CongressIndexEntry,
    CongressTxn,
    Filing,
    Issuer,
    ParseError,
    Politician,
    RawDocument,
    Security,
)
from carney.db.models.congress import FAILED, HOUSE, MANUAL, PARSED, UNPARSED
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.queries.status import HOUSE as HOUSE_SOURCE
from carney.queries.status import source_status
from carney.sources.congress import members, securities
from carney.sources.congress.context import open_congress
from carney.sources.congress.house import ingest as house
from carney.sources.congress.house.index import BASE_URL, index_url
from carney.sources.congress.loader import current_rows, load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report, TxnRow
from carney.sources.prices.tickers import COMPANY_TICKERS_URL
from tests.support import CONGRESS_FIXTURES, MEMBERS_URL, FakeSite, members_site

pytestmark = pytest.mark.db

FIXTURES = CONGRESS_FIXTURES / "house"
TODAY = date(2026, 12, 8)


def pdf_url(doc_id: str) -> str:
    return f"{BASE_URL}/ptr-pdfs/2026/{doc_id}.pdf"


@pytest.fixture
def site() -> FakeSite:
    routes = {index_url(2026): (FIXTURES / "2026FD_subset.zip").read_bytes()}
    for doc_id in ("20034201", "20035821", "20033981", "9116249"):
        routes[pdf_url(doc_id)] = (FIXTURES / f"{doc_id}.pdf").read_bytes()
    return FakeSite(routes)  # 20099999 is listed but not posted: 404


@pytest.fixture
def ctx(settings, clean_db: Engine, site: FakeSite):
    settings.congress.members_url = MEMBERS_URL
    with open_congress(
        settings,
        clean_db,
        house=site.client(),
        senate=FakeSite().client(),
        members=members_site().client(),
    ) as ctx:
        ctx.today_override = TODAY
        yield ctx


def run(ctx, body, kind: str = "daily"):
    with start_run(ctx.engine, source=house.SOURCE, kind=kind, triggered_by="test", params={}) as r:
        body(ctx, r)
    return r


def documents(engine: Engine) -> dict[str, tuple]:
    with Session(engine) as session:
        rows = session.execute(
            select(Filing.accession, CongressDocument.parse_status, CongressDocument.txn_count)
            .join(CongressDocument, CongressDocument.filing_id == Filing.id)
            .where(Filing.source == HOUSE)
        ).all()
    return {accession: (status, count) for accession, status, count in rows}


def test_daily_loads_new_reports(ctx, site: FakeSite) -> None:
    r = run(ctx, house.daily)
    assert r.stats["queued"] == 5
    assert (r.stats["parsed"], r.stats["unparsed"], r.stats["fetch_failed"]) == (3, 1, 1)
    assert documents(ctx.engine) == {
        "20034201": (PARSED, 9),
        "20035821": (PARSED, 3),
        "20033981": (PARSED, 5),
        "9116249": (UNPARSED, 0),
    }
    with Session(ctx.engine) as session:
        filing = session.scalar(select(Filing).where(Filing.accession == "20034201"))
        # Congress reports are public on their filing date, with no time (ING-6, BT-1).
        assert (filing.source, filing.form_type, filing.filed_date, filing.public_date) == (
            HOUSE,
            "PTR",
            date(2026, 3, 31),
            date(2026, 3, 31),
        )
        assert filing.accepted_at is None
        assert filing.url == pdf_url("20034201")
        raw = session.get(RawDocument, filing.raw_document_id)
        assert raw.source == HOUSE
        assert raw.url == pdf_url("20034201")
        # The scan is listed with its link and page count, without rows (CG-4).
        scan = session.scalar(
            select(CongressDocument)
            .join(Filing, Filing.id == CongressDocument.filing_id)
            .where(Filing.accession == "9116249")
        )
        assert (scan.kind, scan.unparsed_reason, scan.pages) == (
            "paper",
            house.SCANNED,
            1,
        )
        # Rick Allen is matched to his member row; filers not in the members list get their own.
        allen = session.scalar(
            select(Politician)
            .join(CongressDocument, CongressDocument.politician_id == Politician.id)
            .join(Filing, Filing.id == CongressDocument.filing_id)
            .where(Filing.accession == "20035821")
        )
        assert allen.bioguide_id == "A000372"
        alford = session.scalar(select(Politician).where(Politician.last_name == "Alford"))
        assert (alford.bioguide_id, alford.state, alford.district) == (None, "MO", 4)
        # Reporting lag (CG-8): traded 2026-03-16, filed 2026-03-31.
        lags = set(
            session.execute(
                select(CongressTxn.lag_days, CongressTxn.late)
                .join(Filing, Filing.id == CongressTxn.filing_id)
                .where(Filing.accession == "20034201")
            ).all()
        )
        assert lags == {(15, False)}
        # Allen's spouse sold on 2026-10-09, reported 2026-11-11: 33 days, on time.
        assert (
            session.scalar(
                select(CongressTxn.lag_days)
                .join(Filing, Filing.id == CongressTxn.filing_id)
                .where(Filing.accession == "20035821", CongressTxn.row_no == 1)
            )
            == 33
        )
        # The report not posted yet waits for the next run.
        waiting = session.get(CongressIndexEntry, (HOUSE, "20099999"))
        assert (waiting.status, waiting.attempts) == ("pending", 1)
        failure = session.scalar(select(ParseError).where(ParseError.document_key == "20099999"))
        assert (failure.source, failure.stage) == (house.SOURCE, "fetch")
        assert get_state(session, members.SOURCE, "refreshed") is not None


def test_running_again_changes_nothing(ctx, site: FakeSite) -> None:
    run(ctx, house.daily)
    with Session(ctx.engine) as session:
        before = session.scalar(select(func.count()).select_from(CongressTxn))
    fetched = len(site.requests)
    r = run(ctx, house.daily)
    assert r.stats["queued"] == 0
    # Only the index and the report still missing are asked for again.
    assert site.urls()[fetched:] == [index_url(2026), pdf_url("20099999")]
    with Session(ctx.engine) as session:
        assert session.scalar(select(func.count()).select_from(CongressTxn)) == before


def test_a_report_never_posted_is_given_up_after_five_tries(ctx, monkeypatch) -> None:
    for _ in range(house.MAX_FETCH_ATTEMPTS):
        run(ctx, house.daily)
    with Session(ctx.engine) as session:
        entry = session.get(CongressIndexEntry, (HOUSE, "20099999"))
        assert (entry.status, entry.attempts) == (FAILED, house.MAX_FETCH_ATTEMPTS)
    # Retrying by hand fetches it again.
    run(ctx, lambda c, r: house.retry_failures(c, r), "retry")
    with Session(ctx.engine) as session:
        assert session.get(CongressIndexEntry, (HOUSE, "20099999")).attempts == 1


def test_an_unreadable_report_is_listed_as_failed_then_retried(ctx, site: FakeSite) -> None:
    site.routes[pdf_url("20033981")] = b"%PDF-1.4 broken"
    run(ctx, house.daily)
    assert documents(ctx.engine)["20033981"] == (FAILED, 0)
    with Session(ctx.engine) as session:
        failure = session.scalar(select(ParseError).where(ParseError.document_key == "20033981"))
        assert (failure.stage, failure.resolved_at) == ("parse", None)
        assert session.scalar(select(Filing.url).where(Filing.accession == "20033981")) == pdf_url(
            "20033981"
        )
    # The site serves the real PDF now; retrying reads the archived copy, still broken ...
    site.routes[pdf_url("20033981")] = (FIXTURES / "20033981.pdf").read_bytes()
    run(ctx, lambda c, r: house.retry_failures(c, r), "retry")
    assert documents(ctx.engine)["20033981"] == (FAILED, 0)
    # ... and a backfill with force fetches it again.
    run(ctx, lambda c, r: house.backfill(c, r, start=date(2026, 1, 1), force=True), "backfill")
    assert documents(ctx.engine)["20033981"] == (PARSED, 5)
    with Session(ctx.engine) as session:
        failure = session.scalar(select(ParseError).where(ParseError.document_key == "20033981"))
        assert failure.resolved_at is not None
        assert get_state(session, house.SOURCE, "coverage") == {"from": "2026-01-01"}


def test_manual_rows_survive_reparsing(ctx) -> None:
    run(ctx, house.daily)
    with Session(ctx.engine) as session:
        filing_id, politician_id = session.execute(
            select(CongressDocument.filing_id, CongressDocument.politician_id)
            .join(Filing, Filing.id == CongressDocument.filing_id)
            .where(Filing.accession == "20034201")
        ).one()
        session.add(
            CongressTxn(
                filing_id=filing_id,
                politician_id=politician_id,
                row_no=1,
                method=MANUAL,
                corrects_row_no=2,
                owner="self",
                asset_text="Apple Inc. (AAPL)",
                stated_ticker="AAPL",
                asset_class="stock",
                asset_key="T:AAPL",
                txn_type="sale",
                txn_date=date(2026, 3, 16),
                amount_low=15_001,
                amount_high=50_000,
                amount_text="$15,001 - $50,000",
                lag_days=15,
            )
        )
        session.commit()
    run(ctx, lambda c, r: house.reparse(c, r, accessions=["20034201"], failed=False), "reparse")
    with Session(ctx.engine) as session:
        rows = session.execute(
            select(CongressTxn.method, CongressTxn.row_no, CongressTxn.amount_low)
            .where(CongressTxn.filing_id == filing_id, *current_rows())
            .order_by(CongressTxn.method, CongressTxn.row_no)
        ).all()
    # Nine parsed rows, the second replaced by the manual correction.
    assert len(rows) == 9
    assert ("manual", 1, 15_001) in rows
    assert ("text", 2, 1_001) not in rows


def _report(doc_id: str, filed: date, status: str, amount_low: int) -> Report:
    row = TxnRow(
        row_no=1,
        clerk_id=None,
        owner="self",
        asset_text="Apple Inc. (AAPL)",
        stated_ticker="AAPL",
        asset_type="ST",
        asset_class="stock",
        txn_type="purchase",
        txn_date=date(2026, 1, 5),
        notification_date=None,
        amount_low=amount_low,
        amount_high=amount_low * 3,
        amount_text="",
        filing_status=status,
    )
    return Report(
        source=HOUSE,
        doc_id=doc_id,
        dataset=house.DATASET,
        filed_date=filed,
        url=pdf_url(doc_id),
        kind="electronic",
        chamber=HOUSE,
        filer_last="Allen",
        filer_first="Richard W.",
        filer_name="Hon. Richard W. Allen",
        state_dst="GA12",
        parse_status=PARSED,
        rows=[row],
    )


def test_an_amending_row_supersedes_the_row_it_restates(ctx) -> None:
    with Session(ctx.engine) as session:
        index = MemberIndex.load(session)
        load = lambda report: load_report(  # noqa: E731
            session, report, index=index, parser_version="test", late_days=45
        )
        load(_report("20000001", date(2026, 1, 20), "new", 1_001))
        load(_report("20000002", date(2026, 2, 20), "amended", 15_001))
        session.commit()
        rows = session.execute(
            select(Filing.accession, CongressTxn.superseded_by_id.is_not(None))
            .join(Filing, Filing.id == CongressTxn.filing_id)
            .order_by(Filing.accession)
        ).all()
        assert rows == [("20000001", True), ("20000002", False)]
        current = session.scalars(select(CongressTxn.amount_low).where(*current_rows())).all()
        assert current == [15_001]
        # Loading the original again keeps the link.
        load(_report("20000001", date(2026, 1, 20), "new", 1_001))
        session.commit()
        assert session.scalars(select(CongressTxn.amount_low).where(*current_rows())).all() == [
            15_001
        ]


def test_status_counts(ctx) -> None:
    run(ctx, house.daily)
    with Session(ctx.engine) as session:
        status = source_status(session, HOUSE_SOURCE, start_date=date(2020, 1, 1))
    counts = status.counts
    assert (counts["filings"], counts["parsed"], counts["unparsed"], counts["failed"]) == (
        4,
        3,
        1,
        0,
    )
    assert counts["transactions"] == 17
    # Allen is a member; Alford, Moran and Cole aren't in the trimmed members list.
    assert (counts["members"], counts["unmatched_filers"]) == (1, 3)
    # Every electronic report was read.
    assert counts["electronic_parsed_permille"] == 1000
    assert status.queue == {"done": 4, "pending": 1}
    assert status.errors == {"fetch": 1}


LISTING = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        [1018724, "AMAZON COM INC", "AMZN", "Nasdaq"],
        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-A", "NYSE"],
        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-B", "NYSE"],
        [1041130, "SPDR DOW JONES INDUSTRIAL AVERAGE ETF TRUST", "DIA", "NYSE"],
        [89800, "SHERWIN WILLIAMS CO", "SHW", "NYSE"],
    ],
}


def assets(engine: Engine) -> dict[str, tuple]:
    with Session(engine) as session:
        rows = session.scalars(select(CongressAssetMap)).all()
        return {
            r.asset_key: (r.status, r.method, r.confidence, r.ticker, r.security_id is not None)
            for r in rows
        }


def test_reported_assets_are_mapped_after_loading(ctx) -> None:
    with Session(ctx.engine) as session:
        ctx.archive.put(
            session,
            source="sec",
            url=COMPANY_TICKERS_URL,
            content=json.dumps(LISTING).encode(),
            content_type="application/json",
        )
        session.commit()
    r = run(ctx, house.daily)
    assert r.stats["assets_collected"] > 0
    found = assets(ctx.engine)
    assert found["T:AAPL"] == ("mapped", "stated_ticker", "high", "AAPL", False)
    assert found["T:BRK-B"][:4] == ("mapped", "stated_ticker", "high", "BRK-B")
    # Its SEC name and the report's differ ("State Street SPDR ..."), but share a word.
    assert found["T:DIA"][:3] == ("mapped", "stated_ticker", "high")
    assert found["T:SHW"][:4] == ("mapped", "stated_ticker", "high", "SHW")
    # Not in this listing: kept at low confidence without a company.
    assert found["T:PYPL"][:3] == ("mapped", "stated_ticker", "low")
    assert found["N:BITCOIN (CRYPTO:BTC)"][0] == "not_security"
    assert found["N:US TREASURY NOTE 4% DUE 7/31/29 (91282CLC3)"][0] == "not_security"
    assert found["N:INVESCO QQQ"][0] == "unresolved"
    with Session(ctx.engine) as session:
        apple = session.scalar(select(Issuer).where(Issuer.cik == "0000320193"))
        assert apple is not None  # created for the price job to price
        # The price job adds the security; linking follows.
        session.add(Security(ticker="AAPL", issuer_id=apple.id, ticker_source="test"))
        session.flush()
        assert securities.link_securities(session) == 1
        session.commit()
    assert assets(ctx.engine)["T:AAPL"][4] is True

    # An override wins and survives mapping again.
    with Session(ctx.engine) as session:
        session.add(CongressAssetOverride(asset_key="N:INVESCO QQQ", ticker="QQQ"))
        session.commit()
    run(ctx, house.daily)
    assert assets(ctx.engine)["N:INVESCO QQQ"][:4] == ("mapped", "override", "high", "QQQ")
