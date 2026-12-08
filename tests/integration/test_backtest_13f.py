"""13F templates on synthetic filings (BT-2b, BT-2c, BT-2d, BT-9): reports count from their filed
dates, amendments from theirs, late filers from when they filed, and entry is at the next open
after the filed date, never the period end (acceptance #4)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from carney.api.app import create_app
from carney.backtest import data13f, runner
from carney.backtest.interface import UNRESOLVED, DataContext, Decision
from carney.backtest.strategies.form13f import (
    ConsensusParams,
    ConsensusTopN,
    FundCopy,
    FundParams,
    MultiFundCopy,
    MultiFundParams,
)
from carney.config import Settings
from carney.db.models import CusipMap
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.loader import load_filings
from carney.sources.sec.form13f.model import Form13F, make_holding
from tests.backtest_support import add_priced, weekdays

pytestmark = pytest.mark.db

QUARTER = date(2025, 3, 31)
FILED = date(2025, 5, 14)  # a Wednesday
RESTATED = date(2025, 6, 10)
LATE = date(2025, 6, 2)
ADDED = date(2025, 6, 20)
DAYS = weekdays(date(2025, 3, 24), 130)
START = date(2025, 4, 1)

AAA, BBB, CCC, UNMAPPED = "000000AA1", "000000BB2", "000000CC3", "000000UU4"
FUND = ("0000900001", "FUND CAPITAL")
OTHER = ("0000900002", "OTHER ADVISORS")
LATER = ("0000900003", "LATER LLC")


def report(
    manager: tuple[str, str],
    filed: date,
    rows: list[tuple[str, int]],
    seq: int,
    *,
    amendment: str | None = None,
) -> Form13F:
    cik, name = manager
    return Form13F(
        accession=f"{cik}-25-{seq:06d}",
        form_type="13F-HR/A" if amendment else "13F-HR",
        manager_cik=cik,
        manager_name=name,
        period_of_report=QUARTER,
        filed_date=filed,
        amendment_no=1 if amendment else None,
        amendment_type=amendment,
        entry_total=len(rows),
        value_total=sum(v for _, v in rows),
        holdings=[
            make_holding(
                i,
                name=f"SECURITY {cusip}",
                title_of_class="COM",
                cusip=cusip,
                figi=None,
                value=str(value),
                amount=str(value),
                amount_type="SH",
                put_call=None,
                discretion="SOLE",
                other_managers=None,
                voting_sole=str(value),
                voting_shared="0",
                voting_none="0",
            )
            for i, (cusip, value) in enumerate(rows, start=1)
        ],
    )


FILINGS = [
    report(FUND, FILED, [(AAA, 600), (BBB, 300), (UNMAPPED, 100)], 1),
    # A restatement replaces the report from its own filing date ...
    report(FUND, RESTATED, [(AAA, 500), (CCC, 500)], 2, amendment="restatement"),
    # ... and a new-holdings amendment adds to it from its own.
    report(FUND, ADDED, [(BBB, 250)], 3, amendment="new_holdings"),
    report(OTHER, FILED, [(AAA, 100)], 1),
    # Filed after the 45-day deadline.
    report(LATER, LATE, [(CCC, 100), (BBB, 100)], 1),
]


def prices_for(ticker: str) -> list[tuple[float, float]]:
    """AAA doubles at the open of the original report's filed date; the rest are flat."""
    if ticker != "AAA":
        return [(10.0, 10.0)] * len(DAYS)
    return [(10.0, 10.0) if d < FILED else (20.0, 20.0) for d in DAYS]


@pytest.fixture
def loaded(clean_db: Engine) -> Engine:
    with Session(clean_db) as session:
        add_priced(session, "SPY", DAYS, [(100.0, 100.0)] * len(DAYS))
        for cusip, ticker in ((AAA, "AAA"), (BBB, "BBB"), (CCC, "CCC")):
            sid = add_priced(session, ticker, DAYS, prices_for(ticker))
            session.add(CusipMap(cusip=cusip, status="mapped", ticker=ticker, security_id=sid))
        load_filings(session, FILINGS)
        session.commit()
    return clean_db


def context(session: Session, settings: Settings, end: date = DAYS[-1]) -> DataContext:
    return DataContext(session=session, settings=settings, start=START, end=end)


def weights(decision: Decision) -> dict[str, float]:
    return {i.label or "": round(i.weight, 4) for i in decision.items}


def test_fund_copy_follows_each_report_from_its_filed_date(
    loaded: Engine, settings: Settings
) -> None:
    with Session(loaded) as session:
        ctx = context(session, settings)
        decisions = list(FundCopy().decisions(ctx, FundParams(manager="900001")))
    assert [(d.public_date, d.as_of) for d in decisions] == [
        (FILED, QUARTER),
        (RESTATED, QUARTER),
        (ADDED, QUARTER),
    ]
    first, restated, added = decisions
    # The restatement is invisible before it was filed.
    assert weights(first) == {"AAA": 0.6, "BBB": 0.3, f"SECURITY {UNMAPPED}": 0.1}
    assert [i.skip for i in first.items] == [None, None, UNRESOLVED]
    assert weights(restated) == {"AAA": 0.5, "CCC": 0.5}
    # The new holdings join the restated report from their filing date.
    assert weights(added) == {"AAA": 0.4, "CCC": 0.4, "BBB": 0.2}
    assert added.ref is not None
    assert added.ref.split()[0] == f"{FUND[0]}-25-000003"
    assert data13f.NOT_POINT_IN_TIME in ctx.notes


def test_a_report_already_public_at_the_start_is_held_from_the_first_day(
    loaded: Engine, settings: Settings
) -> None:
    with Session(loaded) as session:
        ctx = DataContext(session=session, settings=settings, start=date(2025, 6, 12), end=DAYS[-1])
        decisions = list(FundCopy().decisions(ctx, FundParams(manager="900001")))
    assert [d.public_date for d in decisions] == [date(2025, 6, 11), ADDED]
    assert weights(decisions[0]) == {"AAA": 0.5, "CCC": 0.5}


def test_max_holdings_keeps_the_largest(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        decisions = list(
            FundCopy().decisions(
                context(session, settings), FundParams(manager="900001", max_holdings=1)
            )
        )
    assert weights(decisions[0]) == {"AAA": 1.0}


def test_as_held_uses_each_quarters_last_version_at_the_quarter_end(
    loaded: Engine, settings: Settings
) -> None:
    strategy = FundCopy()
    with Session(loaded) as session:
        held = list(
            strategy.as_held(context(session, settings), FundParams(manager="900001")) or []
        )
    assert [(d.public_date, d.as_of) for d in held] == [(ADDED, QUARTER)]
    assert weights(held[0]) == {"AAA": 0.4, "CCC": 0.4, "BBB": 0.2}


def test_multi_fund_weightings(loaded: Engine, settings: Settings) -> None:
    def first(how: str) -> dict[str, float]:
        with Session(loaded) as session:
            params = MultiFundParams(managers=["900001", "900002"], fund_weighting=how)
            decisions = list(MultiFundCopy().decisions(context(session, settings), params))
        assert [d.public_date for d in decisions] == [FILED, RESTATED, ADDED]
        return weights(decisions[0])

    unmapped = f"SECURITY {UNMAPPED}"
    assert first("equal") == {"AAA": 0.8, "BBB": 0.15, unmapped: 0.05}
    assert first("aum") == {
        "AAA": round(700 / 1100, 4),
        "BBB": round(300 / 1100, 4),
        unmapped: round(100 / 1100, 4),
    }
    assert first("consensus") == {"AAA": 0.5, "BBB": 0.25, unmapped: 0.25}


def test_consensus_counts_only_reports_public_by_then(loaded: Engine) -> None:
    def top(day: date) -> tuple[list[tuple[str, int]], int]:
        with Session(loaded) as session:
            found, managers = data13f.consensus(session, QUARTER, day, top=3)
        return [(c.key, c.holders) for c in found], managers

    # Day 45: the late filer and the restatement aren't public yet.
    on_deadline = ([("T:AAA", 2), ("T:BBB", 1), (f"C:{UNMAPPED}", 1)], 2)
    assert top(QUARTER + timedelta(days=45)) == on_deadline
    # Ties go to the larger dollars: CCC $600, BBB $350.
    later = ([("T:AAA", 2), ("T:CCC", 2), ("T:BBB", 2)], 3)
    assert top(ADDED) == later

    # Counting only today's most widely held candidates gives the same answer.
    with Session(loaded) as session:
        derive.rebuild_quarter(session, QUARTER)
        session.commit()
    assert top(QUARTER + timedelta(days=45)) == on_deadline
    assert top(ADDED) == later

    # With one candidate, the floor (two holders today) isn't beaten: everything is counted.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(data13f, "candidates_for", lambda top: 1)
        assert top(QUARTER + timedelta(days=45)) == on_deadline
        assert top(ADDED) == later


def test_consensus_top_n_decides_once_a_quarter(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        decisions = list(
            ConsensusTopN().decisions(
                context(session, settings), ConsensusParams(top_n=2, priced_only=True)
            )
        )
    [d] = decisions
    assert (d.public_date, d.as_of, d.normalize) == (QUARTER + timedelta(days=45), QUARTER, True)
    assert weights(d) == {"AAA": 0.5, "BBB": 0.5}
    assert d.ref == "13F 2025-03-31: 2 managers"


def run(engine: Engine, settings: Settings, strategy: str, **params) -> tuple[int, TestClient]:
    with Session(engine) as session:
        row = runner.create_run(
            session,
            settings,
            strategy,
            {"start": START.isoformat(), "benchmarks": ["SPY"], "cost_bps": 0, **params},
        )
        session.commit()
        run_id = row.id
    assert runner.execute(engine, settings, run_id) == runner.SUCCEEDED
    return run_id, TestClient(create_app(settings, engine=engine))


def test_copying_enters_after_the_filed_date_and_as_held_at_the_quarter_end(
    loaded: Engine, settings: Settings
) -> None:
    run_id, client = run(loaded, settings, "fund_copy", manager="900001")
    trades = client.get(f"/api/backtests/{run_id}/trades", params={"limit": 100}).json()["items"]
    entries = {(t["ticker"], t["entry_date"]) for t in trades}
    # Never the period end: the first open after each filed date.
    assert ("AAA", "2025-05-15") in entries
    assert ("CCC", "2025-06-11") in entries
    assert all(date.fromisoformat(t["entry_date"]) > FILED for t in trades)

    curves = client.get(f"/api/backtests/{run_id}/equity").json()
    series = {s["name"]: s["values"] for s in curves["series"]}
    assert set(series) == {"strategy", "as_held", "SPY"}
    # The copier bought AAA after it doubled; holding it from the quarter end caught the jump.
    assert series["strategy"][-1] == pytest.approx(100_000, rel=1e-6)
    assert series["as_held"][-1] == pytest.approx(140_000)  # 40% in AAA, doubled
    # As weighted, the unmapped 10% stayed in cash.
    day = curves["dates"].index("2025-05-15")
    assert curves["exposure"][day] == pytest.approx(0.9)

    report = client.get(f"/api/backtests/{run_id}").json()
    assert report["bias"]["outcomes"]["unresolved"]["count"] == 1
    assert data13f.NOT_POINT_IN_TIME in report["bias"]["notes"]
    assert report["bias"]["unparsed"] == {"sec-13f": 0}


def test_scaled_weights_stay_fully_invested(loaded: Engine, settings: Settings) -> None:
    run_id, client = run(loaded, settings, "fund_copy", manager="900001", weighting="scaled")
    curves = client.get(f"/api/backtests/{run_id}/equity").json()
    day = curves["dates"].index("2025-05-15")
    assert curves["exposure"][day] == pytest.approx(1.0)


def test_an_unknown_manager_fails_the_run(loaded: Engine, settings: Settings) -> None:
    with Session(loaded) as session:
        row = runner.create_run(
            session, settings, "fund_copy", {"manager": "123", "benchmarks": ["SPY"]}
        )
        session.commit()
        run_id = row.id
    assert runner.execute(loaded, settings, run_id) == runner.FAILED
    detail = TestClient(create_app(settings, engine=loaded)).get(f"/api/backtests/{run_id}").json()
    assert "no 13F filer with CIK 0000000123" in detail["error"]
