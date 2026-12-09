"""The Congress copy template (BT-2e): purchases bought from their report's filing date (BT-1),
"on the trade date" beside it, members, chamber and party at the trade date, amounts as ranges
(BT-3), and the bias report's unresolved assets and unread reports (BT-8)."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.backtest import runner
from carney.backtest.interface import UNRESOLVED, DataContext
from carney.backtest.strategies.congress import NOT_POINT_IN_TIME, CongressCopy, CongressParams
from carney.config import Settings
from carney.db.models import CongressAssetMap, Issuer, Politician, PoliticianTerm
from carney.db.models.congress import HOUSE, PARSED, SENATE, UNPARSED
from carney.sources.congress.loader import load_report
from carney.sources.congress.members import MemberIndex
from carney.sources.congress.model import Report, TxnRow
from carney.sources.congress.names import person_key
from tests.backtest_support import add_priced, weekdays

pytestmark = pytest.mark.db

ALFORD = "A000379"
CRUZ = "C001098"
DAYS = weekdays(date(2025, 3, 3), 120)


def _row(
    no: int,
    *,
    ticker: str | None,
    text: str,
    kind: str = "purchase",
    traded: date,
    low: int = 1_001,
    high: int | None = 15_000,
    asset_class: str = "stock",
    owner: str = "self",
) -> TxnRow:
    return TxnRow(
        row_no=no,
        clerk_id=None,
        owner=owner,
        asset_text=text,
        stated_ticker=ticker,
        asset_type="ST",
        asset_class=asset_class,
        txn_type=kind,
        txn_date=traded,
        notification_date=None,
        amount_low=low,
        amount_high=high,
        amount_text="",
        filing_status="new",
    )


def _report(
    source: str,
    doc_id: str,
    filed: date,
    rows: list[TxnRow],
    *,
    last: str,
    first: str,
    seat: str,
    status: str = PARSED,
) -> Report:
    return Report(
        source=source,
        doc_id=doc_id,
        dataset=f"{source}-test",
        filed_date=filed,
        url=f"https://{source}.test/{doc_id}",
        kind="electronic" if status == PARSED else "paper",
        chamber=source,
        filer_last=last,
        filer_first=first,
        filer_name=f"Hon. {first} {last}",
        state_dst=seat,
        parse_status=status,
        unparsed_reason=None if status == PARSED else "scanned paper report",
        pages=None if status == PARSED else 2,
        rows=rows,
    )


def _member(
    session: Session, bioguide: str, first: str, last: str, chamber: str, state: str, party: str
) -> None:
    p = Politician(
        bioguide_id=bioguide,
        first_name=first,
        last_name=last,
        full_name=f"{first} {last}",
        last_name_key=person_key(last),
        chamber=chamber,
        state=state,
        district=4 if chamber == HOUSE else None,
        party=party,
        current=True,
    )
    session.add(p)
    session.flush()
    session.add(
        PoliticianTerm(
            politician_id=p.id,
            chamber=chamber,
            state=state,
            district=4 if chamber == HOUSE else None,
            party=party,
            start=date(2023, 1, 3),
            end=date(2027, 1, 3),
        )
    )


def _priced(session: Session, ticker: str, cik: str, closes: list[float]) -> int:
    issuer = Issuer(cik=cik, name=f"{ticker} Inc", name_as_of=date(2025, 1, 1), ticker=ticker)
    session.add(issuer)
    session.flush()
    security = add_priced(session, ticker, DAYS, [(c, c) for c in closes], issuer_id=issuer.id)
    session.add(
        CongressAssetMap(
            asset_key=f"T:{ticker}",
            status="mapped",
            method="stated_ticker",
            confidence="high",
            ticker=ticker,
            security_id=security,
            issuer_id=issuer.id,
            asset_text=f"{ticker} Inc ({ticker})",
            stated_ticker=ticker,
            asset_class="stock",
            rows=1,
        )
    )
    return security


@pytest.fixture
def loaded(clean_db: Engine) -> Engine:
    with Session(clean_db) as session:
        _member(session, ALFORD, "Mark", "Alford", HOUSE, "MO", "Republican")
        _member(session, CRUZ, "Ted", "Cruz", SENATE, "TX", "Republican")
        session.flush()
        index = MemberIndex.load(session)
        reports = [
            # Alford buys NVDA twice in one report (one position) and an unmapped private stock;
            # filed Friday 2025-03-14.
            _report(
                HOUSE,
                "20000001",
                date(2025, 3, 14),
                [
                    _row(1, ticker="NVDA", text="NVIDIA (NVDA)", traded=date(2025, 3, 4)),
                    _row(
                        2,
                        ticker="NVDA",
                        text="NVIDIA (NVDA)",
                        traded=date(2025, 3, 5),
                        low=15_001,
                        high=50_000,
                        owner="spouse",
                    ),
                    _row(3, ticker=None, text="Acme Private Holdings", traded=date(2025, 3, 4)),
                    # A Treasury: not a listed security, never bought.
                    _row(
                        4,
                        ticker=None,
                        text="US Treasury Bill",
                        traded=date(2025, 3, 4),
                        asset_class="government",
                    ),
                    # A sale isn't copied.
                    _row(
                        5, ticker="AAPL", text="Apple (AAPL)", kind="sale", traded=date(2025, 3, 6)
                    ),
                ],
                last="Alford",
                first="Mark",
                seat="MO04",
            ),
            # Cruz buys AAPL, open-ended; filed Monday 2025-03-24.
            _report(
                SENATE,
                "aaaa0001",
                date(2025, 3, 24),
                [
                    _row(
                        1,
                        ticker="AAPL",
                        text="Apple (AAPL)",
                        traded=date(2025, 3, 10),
                        low=1_000_001,
                        high=None,
                    )
                ],
                last="Cruz",
                first="Ted",
                seat="TX",
            ),
            # A scan nobody entered rows for.
            _report(
                HOUSE,
                "9000001",
                date(2025, 3, 20),
                [],
                last="Alford",
                first="Mark",
                seat="MO04",
                status=UNPARSED,
            ),
        ]
        for report in reports:
            load_report(session, report, index=index, parser_version="test", late_days=45)
        # NVDA rises a dollar a day; AAPL is flat; so is SPY.
        _priced(session, "NVDA", "0001045810", [100.0 + i for i in range(len(DAYS))])
        _priced(session, "AAPL", "0000320193", [200.0] * len(DAYS))
        add_priced(session, "SPY", DAYS, [(100.0, 100.0)] * len(DAYS))
        session.commit()
    return clean_db


def _decisions(engine: Engine, settings: Settings, **params: object):
    p = CongressParams.model_validate({"start": "2025-03-03", **params})
    with Session(engine) as session:
        ctx = DataContext(session, settings, p.start, date(2025, 8, 1))
        return list(CongressCopy().decisions(ctx, p)), ctx.notes


def test_purchases_from_the_filing_date(loaded: Engine, settings: Settings) -> None:
    decisions, notes = _decisions(loaded, settings)
    by_label = {d.items[0].label: d for d in decisions}
    # NVDA (two rows, one position), the private stock (unresolved) and Cruz's AAPL; no
    # Treasury, no sale.
    assert sorted(by_label) == ["AAPL", "Acme Private Holdings", "NVDA"]
    nvda = by_label["NVDA"]
    assert (nvda.public_date, nvda.as_of) == (date(2025, 3, 14), date(2025, 3, 4))
    assert nvda.ref == f"house:20000001 {ALFORD}"
    # Midpoint of the summed range: (16,002 + 65,000) / 2.
    assert nvda.items[0].value == 40_501
    assert by_label["Acme Private Holdings"].items[0].skip == UNRESOLVED
    # Open-ended: counts as its lower bound.
    assert by_label["AAPL"].items[0].value == 1_000_001
    assert NOT_POINT_IN_TIME in notes
    assert any("open-ended" in n for n in notes)


def test_who_and_what_is_copied(loaded: Engine, settings: Settings) -> None:
    def labels(**params: object) -> list[str | None]:
        return sorted(d.items[0].label or "" for d in _decisions(loaded, settings, **params)[0])

    assert labels(members=[ALFORD.lower()]) == ["Acme Private Holdings", "NVDA"]
    assert labels(chamber="senate") == ["AAPL"]
    assert labels(party="Democrat") == []
    assert labels(party="Republican", chamber="house") == ["Acme Private Holdings", "NVDA"]
    assert labels(min_amount=1_000_000) == ["AAPL"]
    # Only the spouse's NVDA row.
    [spouse] = _decisions(loaded, settings, owners=["spouse"])[0]
    assert (spouse.items[0].label, spouse.items[0].value) == ("NVDA", 32_500.5)
    # Sizing weights: lower bounds, or equal.
    lower = {
        d.items[0].label: d.items[0].value for d in _decisions(loaded, settings, amount="lower")[0]
    }
    assert lower["NVDA"] == 16_002
    equal = {d.items[0].value for d in _decisions(loaded, settings, amount="equal")[0]}
    assert equal == {1.0}


def test_the_backtest_end_to_end(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        run = runner.create_run(
            session,
            settings,
            "congress_copy",
            {"start": "2025-03-03", "hold_days": 10, "benchmarks": ["SPY"]},
        )
        session.commit()
        run_id = run.id
    assert runner.execute(loaded, settings, run_id) == runner.SUCCEEDED
    client = TestClient(create_app(settings, engine=loaded))
    detail = client.get(f"/api/backtests/{run_id}").json()
    assert detail["as_held_label"] == "On the trade date"
    assert "45 days" in detail["as_held_note"]
    assert detail["snapshot"]["congress"] == "2025-03-24"
    bias = detail["bias"]
    assert bias["outcomes"]["entered"]["count"] == 2
    assert bias["outcomes"]["unresolved"]["count"] == 1
    # The scan is a House report nobody entered rows for.
    assert bias["unparsed"] == {"congress-house": 1, "congress-senate": 0}
    trades = {t["ticker"]: t for t in client.get(f"/api/backtests/{run_id}/trades").json()["items"]}
    # Bought at the first open after the filing date (BT-1): Monday 17th, Tuesday 25th.
    assert trades["NVDA"]["entry_date"] == "2025-03-17"
    assert trades["AAPL"]["entry_date"] == "2025-03-25"
    assert trades["NVDA"]["filings"] == [
        {"accession": "20000001", "url": "https://house.test/20000001", "source": "house"}
    ]
    # On the trade date, NVDA is bought nine trading days earlier, cheaper: it returns more.
    metrics = detail["metrics"]
    assert metrics["as_held"]["full"]["total_return"] > metrics["periods"]["full"]["total_return"]
    strategies = {s["name"]: s for s in client.get("/api/backtests/strategies").json()}
    assert strategies["congress_copy"]["as_held_label"] == "On the trade date"
    assert strategies["fund_copy"]["as_held_label"] == "As held"
