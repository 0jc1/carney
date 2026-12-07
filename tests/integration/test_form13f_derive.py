"""Quarter-over-quarter changes and the derived 13F tables on two synthetic quarters (S-17)."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from carney.db.models import (
    CorporateAction,
    CusipMap,
    Filer,
    Filing13F,
    Issuer,
    ManagerQuarter13F,
    Quarter13F,
    SecurityQuarter13F,
)
from carney.db.models import Security as SecurityRow
from carney.ingest.runs import start_run
from carney.sources.sec.form13f import derive
from carney.sources.sec.form13f.loader import load_filings
from carney.sources.sec.form13f.model import Form13F, make_holding

pytestmark = pytest.mark.db

PREV, QUARTER = date(2025, 12, 31), date(2026, 3, 31)
AAPL, MSFT, NVDA, TSLA, AMZN, WMT = (
    "037833100",
    "594918104",
    "67066G104",
    "88160R101",
    "023135106",
    "931142103",
)
#: One company whose CUSIP changed between the quarters (a reverse split, say).
META_OLD, META_NEW = "30303M102", "02079K305"

#: (cik, name) of the managers.
ALPHA = ("0000900001", "ALPHA CAPITAL")
DELTA = ("0000900002", "DELTA ADVISORS")
ECHO = ("0000900003", "ECHO PARTNERS")
BRAVO = ("0000900004", "BRAVO NEW FUND")  # first report this quarter
CHARLIE = ("0000900005", "CHARLIE LATE LLC")  # hasn't filed this quarter yet
FOXTROT = ("0000900006", "FOXTROT THOUSANDS")  # values in thousands after 2023

#: Rows: (cusip, shares, dollars, put/call).
Row = tuple[str, int, int, str | None]


def filing(manager: tuple[str, str], quarter: date, rows: list[Row], seq: int) -> Form13F:
    cik, name = manager
    filed = date(quarter.year + (quarter.month == 12), 2 if quarter.month == 12 else 5, 10)
    holdings = [
        make_holding(
            i,
            name=f"SECURITY {cusip}",
            title_of_class="COM" if put_call is None else put_call,
            cusip=cusip,
            figi=None,
            value=str(value),
            amount=str(shares),
            amount_type="SH",
            put_call=put_call,
            discretion="SOLE",
            other_managers=None,
            voting_sole=str(shares),
            voting_shared="0",
            voting_none="0",
        )
        for i, (cusip, shares, value, put_call) in enumerate(rows, start=1)
    ]
    return Form13F(
        accession=f"{cik}-{filed.year % 100:02d}-{seq:06d}",
        form_type="13F-HR",
        manager_cik=cik,
        manager_name=name,
        period_of_report=quarter,
        filed_date=filed,
        entry_total=len(rows),
        value_total=sum(r[2] for r in rows),
        holdings=holdings,
    )


FILINGS = [
    # The quarter before: NVDA at $100, everything else at $10.
    filing(
        ALPHA,
        PREV,
        [
            (AAPL, 100, 1000, None),
            (MSFT, 50, 500, None),
            (AMZN, 10, 100, None),
            (NVDA, 100, 10000, None),
            (TSLA, 10, 100, None),
            (META_OLD, 30, 300, None),
        ],
        1,
    ),
    filing(
        DELTA, PREV, [(AAPL, 100, 1000, None), (NVDA, 100, 10000, None), (TSLA, 10, 100, None)], 1
    ),
    filing(
        ECHO, PREV, [(AAPL, 100, 1000, None), (NVDA, 100, 10000, None), (TSLA, 10, 100, None)], 1
    ),
    filing(CHARLIE, PREV, [(AAPL, 40, 400, None)], 1),
    # This quarter: NVDA split 2-for-1 (now $50); TSLA's recorded 4-for-1 split didn't happen.
    filing(
        ALPHA,
        QUARTER,
        [
            (AAPL, 150, 1500, None),
            (MSFT, 50, 500, None),
            (NVDA, 200, 10000, None),
            (TSLA, 10, 100, None),
            (META_NEW, 30, 300, None),
            (WMT, 5, 50, None),
            (MSFT, 20, 200, "CALL"),
        ],
        2,
    ),
    filing(
        DELTA,
        QUARTER,
        [(AAPL, 100, 1000, None), (NVDA, 200, 10000, None), (TSLA, 10, 100, None)],
        2,
    ),
    filing(
        ECHO, QUARTER, [(AAPL, 100, 1000, None), (NVDA, 200, 10000, None), (TSLA, 10, 100, None)], 2
    ),
    filing(BRAVO, QUARTER, [(AAPL, 20, 200, None)], 1),
    # In thousands: $10,000 of AAPL reported as 10.
    filing(
        FOXTROT, QUARTER, [(AAPL, 1000, 10, None), (NVDA, 100, 5, None), (TSLA, 100, 1, None)], 1
    ),
]


@pytest.fixture
def loaded(clean_db: Engine, monkeypatch: pytest.MonkeyPatch) -> Engine:
    # Few filers here: judge units on CUSIPs held by four filings.
    monkeypatch.setattr(derive, "UNITS_MIN_PEERS", 4)
    with Session(clean_db) as session:
        securities = {}
        for i, ticker in enumerate(("AAPL", "MSFT", "NVDA", "TSLA", "META"), start=1):
            issuer = Issuer(cik=f"00000001{i:02d}", name=f"{ticker} INC", name_as_of=PREV)
            session.add(issuer)
            session.flush()
            security = SecurityRow(
                ticker=ticker, issuer_id=issuer.id, ticker_source="company_tickers", listed=True
            )
            session.add(security)
            session.flush()
            securities[ticker] = security
        for cusip, ticker in (
            (AAPL, "AAPL"),
            (MSFT, "MSFT"),
            (NVDA, "NVDA"),
            (TSLA, "TSLA"),
            (META_OLD, "META"),
            (META_NEW, "META"),
        ):
            security = securities[ticker]
            session.add(
                CusipMap(
                    cusip=cusip,
                    status="mapped",
                    ticker=ticker,
                    issuer_id=security.issuer_id,
                    security_id=security.id,
                    source="openfigi",
                    confidence="high",
                )
            )
        session.add_all(
            [
                CorporateAction(
                    security_id=securities["NVDA"].id,
                    date=date(2026, 2, 15),
                    kind="split",
                    value=2.0,
                    provider="test",
                ),
                CorporateAction(
                    security_id=securities["TSLA"].id,
                    date=date(2026, 3, 1),
                    kind="split",
                    value=4.0,
                    provider="test",
                ),
            ]
        )
        load_filings(session, FILINGS)
        session.commit()
    return clean_db


def rebuild(engine: Engine, **kwargs) -> int:
    with start_run(engine, source="sec-13f", kind="rebuild", triggered_by="test") as run:
        return derive.rebuild(sessionmaker(engine), engine, run, **kwargs)


def manager_id(session: Session, manager: tuple[str, str]) -> int:
    return session.scalar(select(Filer.id).where(Filer.cik == manager[0]))


def manager_row(session: Session, manager: tuple[str, str]) -> ManagerQuarter13F | None:
    return session.get(ManagerQuarter13F, (manager_id(session, manager), QUARTER))


def security_row(session: Session, key: str, kind: str = "SH") -> SecurityQuarter13F | None:
    return session.get(SecurityQuarter13F, (QUARTER, key, kind))


def positions(session: Session, **filters) -> list[dict]:
    if "manager_id" in filters:
        query = derive.positions_query(manager=True)
    else:
        query = derive.positions_query(cusips=True)
    rows = session.execute(text(query), derive.position_params(QUARTER, **filters))
    return [dict(row._mapping) for row in rows]


def test_previous_quarter() -> None:
    assert derive.previous_quarter(date(2026, 3, 31)) == date(2025, 12, 31)
    assert derive.previous_quarter(date(2026, 12, 31)) == date(2026, 9, 30)
    assert derive.previous_quarter(date(2026, 5, 17)) == date(2026, 3, 31)


def test_rebuild_changes(loaded: Engine) -> None:
    # Both quarters were loaded, so both are dirty, and the (empty) one after the last.
    assert rebuild(loaded) == 3
    with Session(loaded) as session:
        changes = {
            (p["position_key"], p["kind"]): p["change"]
            for p in positions(session, manager_id=manager_id(session, ALPHA))
        }
        assert changes == {
            ("T:AAPL", "SH"): "added",
            ("T:MSFT", "SH"): "unchanged",
            # 100 shares became 200 in the 2-for-1 split.
            ("T:NVDA", "SH"): "unchanged",
            ("T:TSLA", "SH"): "unchanged",
            # A new CUSIP for the same security is the same position.
            ("T:META", "SH"): "unchanged",
            (f"C:{WMT}", "SH"): "new",
            (f"C:{AMZN}", "SH"): "sold_out",
            ("T:MSFT", "CALL"): "new",
        }

        alpha = manager_row(session, ALPHA)
        assert alpha is not None
        assert (alpha.positions, alpha.options, alpha.has_previous) == (6, 1, True)
        assert (alpha.long_value, alpha.reported_value, alpha.prev_long_value) == (
            12450,
            12650,
            12000,
        )
        assert (alpha.new_positions, alpha.added, alpha.reduced) == (1, 1, 0)
        assert (alpha.unchanged, alpha.sold_out) == (4, 1)
        # Bought 50 AAPL at $10 and new WMT for $50; sold AMZN worth $100.
        assert (alpha.bought, alpha.sold) == (550, 100)
        assert alpha.turnover == pytest.approx(100 / ((12450 + 12000) / 2))
        assert alpha.top10_weight == pytest.approx(1.0)

        # No report the quarter before: no changes, only first_report.
        bravo = manager_row(session, BRAVO)
        assert bravo is not None
        assert (bravo.has_previous, bravo.turnover, bravo.bought) == (False, None, None)
        # Hasn't filed this quarter: not a seller of anything.
        assert manager_row(session, CHARLIE) is None
        assert session.get(ManagerQuarter13F, (manager_id(session, CHARLIE), PREV)) is not None

        aapl = security_row(session, "T:AAPL")
        assert aapl is not None
        assert (aapl.holders, aapl.prev_holders, aapl.first_report) == (5, 3, 2)
        assert (aapl.added, aapl.unchanged, aapl.sold_out, aapl.new_holders) == (1, 2, 0, 0)
        assert (aapl.ticker, aapl.cusip) == ("AAPL", AAPL)

        nvda = security_row(session, "T:NVDA")
        assert nvda is not None
        assert (nvda.split_factor, nvda.flags) == (2.0, [])
        assert (nvda.prev_shares, nvda.shares) == (600, 700)
        assert (nvda.unchanged, nvda.first_report) == (3, 1)

        tsla = security_row(session, "T:TSLA")
        assert tsla is not None
        assert (tsla.split_factor, tsla.flags) == (1.0, ["split_unconfirmed"])
        assert tsla.unchanged == 3

        meta = security_row(session, "T:META")
        assert meta is not None
        assert (meta.cusip, meta.unchanged, meta.holders) == (META_NEW, 1, 1)

        amzn = security_row(session, f"C:{AMZN}")
        assert amzn is not None
        assert (amzn.holders, amzn.sold_out, amzn.sold, amzn.ticker) == (0, 1, 100, None)

        call = security_row(session, "T:MSFT", "CALL")
        assert call is not None
        assert (call.holders, call.new_holders, call.value) == (1, 1, 200)

        quarter = session.get(Quarter13F, QUARTER)
        assert quarter is not None
        assert (quarter.managers, quarter.filings) == (5, 5)
        assert quarter.rebuilt_at is not None
        assert quarter.rebuilt_at >= quarter.dirty_at
        assert derive.dirty_quarters(session) == []


def test_units_corrected_and_flagged(loaded: Engine) -> None:
    rebuild(loaded)
    with Session(loaded) as session:
        fixes = dict(
            session.execute(
                select(Filer.cik, Filing13F.unit_fix)
                .join(Filer, Filer.id == Filing13F.manager_id)
                .where(Filing13F.quarter == QUARTER)
            ).all()
        )
        assert fixes[FOXTROT[0]] == 1000
        assert {cik: fix for cik, fix in fixes.items() if cik != FOXTROT[0]} == {
            cik: 1.0 for cik in fixes if cik != FOXTROT[0]
        }
        foxtrot_filing = session.scalar(
            select(Filing13F).where(Filing13F.manager_id == manager_id(session, FOXTROT))
        )
        assert foxtrot_filing is not None
        assert "units" in foxtrot_filing.flags
        assert foxtrot_filing.value_sum == 16  # the raw values are kept
        foxtrot = manager_row(session, FOXTROT)
        assert foxtrot is not None
        assert foxtrot.long_value == 16000


def test_page_queries_match_the_rebuild(loaded: Engine) -> None:
    rebuild(loaded)
    with Session(loaded) as session:
        by_cusip = positions(session, cusips=[AAPL])
        assert sorted((p["change"], p["shares"]) for p in by_cusip) == [
            ("added", 150),
            ("first_report", 20),
            ("first_report", 1000),
            ("unchanged", 100),
            ("unchanged", 100),
        ]
        # The stored split factor is applied to filtered queries too.
        nvda = [
            p
            for p in positions(session, manager_id=manager_id(session, DELTA))
            if p["position_key"] == "T:NVDA"
        ]
        assert [(p["change"], p["prev_shares"], p["split_factor"]) for p in nvda] == [
            ("unchanged", 200, 2.0)
        ]


def test_incremental_rebuild_equals_full(loaded: Engine) -> None:
    rebuild(loaded)

    def snapshot() -> tuple[list, list]:
        with Session(loaded) as session:
            managers = [
                tuple(getattr(m, c.key) for c in ManagerQuarter13F.__table__.columns)
                for m in session.scalars(
                    select(ManagerQuarter13F).order_by(
                        ManagerQuarter13F.quarter, ManagerQuarter13F.manager_id
                    )
                )
            ]
            securities = [
                tuple(getattr(s, c.key) for c in SecurityQuarter13F.__table__.columns)
                for s in session.scalars(
                    select(SecurityQuarter13F).order_by(
                        SecurityQuarter13F.quarter,
                        SecurityQuarter13F.position_key,
                        SecurityQuarter13F.kind,
                    )
                )
            ]
            return managers, securities

    incremental = snapshot()
    assert rebuild(loaded) == 0  # nothing changed since
    assert rebuild(loaded, everything=True) == 3
    assert snapshot() == incremental
    assert rebuild(loaded, quarters=[date(2026, 2, 1)]) == 1
    assert snapshot() == incremental


def test_new_split_marks_quarter_dirty(loaded: Engine) -> None:
    rebuild(loaded)
    with Session(loaded) as session:
        msft = session.scalar(select(SecurityRow.id).where(SecurityRow.ticker == "MSFT"))
        session.add(
            CorporateAction(
                security_id=msft, date=date(2026, 1, 20), kind="split", value=3.0, provider="test"
            )
        )
        session.commit()
    assert rebuild(loaded) == 1
    with Session(loaded) as session:
        msft_row = security_row(session, "T:MSFT")
        # One holder in both quarters: too few to check, so the split is applied, and ALPHA's
        # unchanged 50 shares now look like a sale of two thirds.
        assert msft_row is not None
        assert (msft_row.split_factor, msft_row.reduced) == (3.0, 1)


def test_busy(loaded: Engine) -> None:
    with loaded.connect() as other:
        other.execute(text("SELECT pg_advisory_lock(:k)"), {"k": derive.LOCK_KEY})
        with pytest.raises(derive.RebuildBusyError):
            rebuild(loaded)
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": derive.LOCK_KEY})
        other.commit()


def test_split_inferred_from_holders(loaded: Engine) -> None:
    goog = "02079K107"  # no mapping, no prices: only holders' shares show the 3-for-1 split
    extra = []
    for i in range(10):
        manager = (f"00009001{i:02d}", f"GOLF FUND {i}")
        extra.append(filing(manager, PREV, [(goog, 10 * (i + 1), 1000 * (i + 1), None)], 1))
        extra.append(filing(manager, QUARTER, [(goog, 30 * (i + 1), 1000 * (i + 1), None)], 2))
    # One of them also bought more: still "added" after the split.
    extra[-1].holdings[0] = extra[-1].holdings[0]._replace(amount=330, value=11000)
    with Session(loaded) as session:
        load_filings(session, extra)
        session.commit()
    rebuild(loaded)
    with Session(loaded) as session:
        row = security_row(session, f"C:{goog}")
        assert row is not None
        assert (row.split_factor, row.flags) == (3.0, ["split_inferred"])
        assert (row.unchanged, row.added, row.reduced) == (9, 1, 0)
