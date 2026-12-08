"""CUSIP mapping (ID-1 to ID-4) on a real 13F filing, with a fake OpenFIGI and SEC ticker list."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine, select

from carney.config import Settings
from carney.db.models import (
    CusipMap,
    CusipOverride,
    Issuer,
    IssuerTicker,
    Quarter13F,
    Security,
)
from carney.ingest.runs import start_run
from carney.net.sec import SecClient
from carney.sources.identifiers import mapping
from carney.sources.identifiers.list13f import LIST_PAGE
from carney.sources.identifiers.sic import SUBMISSIONS_URL
from carney.sources.prices.tickers import COMPANY_TICKERS_URL
from carney.sources.sec.context import SecContext, open_sec
from carney.sources.sec.form13f.loader import load_filings
from carney.sources.sec.form13f.xml_parser import parse_13f_submission
from tests.integration.test_sec_pipeline import FakeSec, NoLimit
from tests.support import (
    SEC_FIXTURES,
    VALID_UA,
    FakeFigi,
    figi_listing,
    form13f_submission,
)

pytestmark = pytest.mark.db

KITE = "0000919574-26-005428"
Q2 = date(2026, 6, 30)
ABIVAX = "00370M103"
CAESARS = "12769G100"
ECHOSTAR = "278768106"
GPN_NOTE = "37940XAU6"
OPTIMUM = "02156K103"
SILICON_MOTION = "82706C108"
SMCI_NOTE = "86800UAF1"

LISTING = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [1956827, "Abivax SA", "ABVX", "Nasdaq"],
        [1590895, "Caesars Entertainment, Inc.", "CZR", "Nasdaq"],
        # SATS is someone else's now; EchoStar used it (its Form 4s say so).
        [1999999, "Satellite Holdings Corp", "SATS", "NYSE"],
        [1702780, "Optimum Communications, Inc.", "OPTU", "NYSE"],
    ],
}
FIGI = {
    ABIVAX: [
        figi_listing("ABVX", name="ABIVAX SA-ADR", security_type2="Depositary Receipt"),
        figi_listing("ABVX", "UQ", name="ABIVAX SA-ADR"),
        figi_listing("ABVX", "GR", name="ABIVAX SA-ADR"),
    ],
    CAESARS: [figi_listing("CZR", name="CAESARS ENTERTAINMENT INC")],
    ECHOSTAR: [figi_listing("SATS", name="ECHOSTAR CORP-A")],
    GPN_NOTE: [
        figi_listing("GPN 1.5 03/01/31", "", sector="Corp", name="GLOBAL PAYMENTS INC"),
    ],
    SILICON_MOTION: [figi_listing("1418437D", name="SILICON MOTION TECHNOL-ADR")],
}


CAESARS_CIK = "0001590895"
LIST_URL = "https://www.sec.gov/files/investment/13flist2026q3.txt"


@pytest.fixture
def fake_sec() -> FakeSec:
    fake = FakeSec()
    fake.routes[COMPANY_TICKERS_URL] = json.dumps(LISTING).encode()
    fake.routes[LIST_PAGE] = b'<a href="/files/investment/13flist2026q3.txt">TXT</a>'
    fake.routes[LIST_URL] = (SEC_FIXTURES / "13flist2026q3_subset.txt").read_bytes()
    fake.routes[SUBMISSIONS_URL.format(cik=CAESARS_CIK)] = json.dumps(
        {"cik": "1590895", "sic": "7011", "sicDescription": "Hotels & Motels"}
    ).encode()
    return fake


@pytest.fixture
def figi() -> FakeFigi:
    return FakeFigi(FIGI)


@pytest.fixture
def ctx(clean_db: Engine, fake_sec: FakeSec, tmp_path: Path) -> Iterator[SecContext]:
    settings = Settings(
        _env_file=None, general={"data_dir": tmp_path / "data"}, sec={"user_agent": VALID_UA}
    )
    client = SecClient(
        VALID_UA,
        NoLimit(),
        transport=httpx.MockTransport(fake_sec),
        max_attempts=1,
        sleep=lambda s: None,
    )
    with open_sec(settings, clean_db, client=client) as context:
        context.today_override = date(2026, 9, 4)
        with context.sessions() as session:
            load_filings(session, [parse_13f_submission(form13f_submission(KITE))])
            echostar = Issuer(cik="0001415404", name="EchoStar CORP", name_as_of=date(2024, 1, 1))
            session.add(echostar)
            session.flush()
            session.add(
                IssuerTicker(
                    issuer_id=echostar.id,
                    ticker="SATS",
                    source="form345",
                    first_seen=date(2020, 1, 1),
                    last_seen=date(2026, 5, 1),
                )
            )
            session.add(CusipOverride(cusip=SMCI_NOTE, no_security=True, note="a convertible"))
            session.commit()
        yield context


def run_mapping(ctx: SecContext, figi: FakeFigi, **kwargs):
    with start_run(ctx.engine, source=mapping.SOURCE, kind="map") as run:
        mapping.map_cusips(ctx, run, figi.client(), **kwargs)
    return run


def mappings(ctx: SecContext) -> dict[str, CusipMap]:
    with ctx.sessions() as session:
        return {row.cusip: row for row in session.scalars(select(CusipMap))}


def cik_of(ctx: SecContext, issuer_id: int | None) -> str | None:
    with ctx.sessions() as session:
        return session.scalar(select(Issuer.cik).where(Issuer.id == issuer_id))


def test_mapping_run(ctx: SecContext, figi: FakeFigi, fake_sec: FakeSec) -> None:
    run = run_mapping(ctx, figi)
    found = mappings(ctx)
    assert set(found) == {
        ABIVAX,
        CAESARS,
        ECHOSTAR,
        GPN_NOTE,
        OPTIMUM,
        SILICON_MOTION,
        SMCI_NOTE,
    }
    # Collected from the filing: the latest quarter's long value (options left out), holders.
    assert (found[ABIVAX].value, found[ABIVAX].holders) == (3786183 + 36271773, 1)
    assert (found[ABIVAX].name, found[ABIVAX].first_quarter) == ("ABIVAX SA", Q2)
    # SEC's 13(f) list names it too.
    assert (found[SMCI_NOTE].list_name, found[SMCI_NOTE].list_class) == (
        "SUPER MICRO COMPUTER INC",
        "NOTE 6/1",
    )

    # One request, most valuable first; the override is never looked up.
    [request] = figi.requests
    assert SMCI_NOTE not in request
    assert request[0] == CAESARS
    assert figi.headers[0]["user-agent"] == "carney"

    def summary(cusip: str) -> tuple:
        row = found[cusip]
        return (row.status, row.ticker, row.source, row.confidence, cik_of(ctx, row.issuer_id))

    assert summary(ABIVAX) == ("mapped", "ABVX", "openfigi", "high", "0001956827")
    assert found[ABIVAX].exchange == "US"  # the composite listing
    assert summary(CAESARS) == ("mapped", "CZR", "openfigi", "high", "0001590895")
    # The ticker belongs to another company now: EchoStar is found by its earlier use of it.
    assert summary(ECHOSTAR) == ("mapped", "SATS", "openfigi", "high", "0001415404")
    assert "Satellite Holdings" in found[ECHOSTAR].note
    assert summary(GPN_NOTE) == ("unlisted", None, "openfigi", "high", None)
    assert found[GPN_NOTE].market_sector == "Corp"
    assert summary(SILICON_MOTION) == ("unlisted", None, "openfigi", "high", None)
    assert found[SILICON_MOTION].note == "delisted"
    # Unknown to OpenFIGI, found by name.
    assert summary(OPTIMUM) == ("mapped", "OPTU", "name", "low", "0001702780")
    assert summary(SMCI_NOTE) == ("unlisted", None, "manual", "high", None)
    assert found[SMCI_NOTE].note == "a convertible"
    assert run.stats["figi_requests"] == 1
    assert run.stats["cusips_mapped"] == 3
    # Q2 is complete by September 4th: ABVX, CZR, SATS and OPTU have tickers, the notes don't.
    long_value = sum(r.value for r in found.values())
    mapped = sum(r.value for r in found.values() if r.status == "mapped")
    assert run.stats["coverage_quarter"] == "2026-06-30"
    assert run.stats["coverage_pct"] == round(100 * mapped / long_value, 2)

    # New companies are created for the price job; their names come from SEC's list.
    with ctx.sessions() as session:
        assert session.scalar(select(Issuer.name).where(Issuer.cik == "0001590895")) == (
            "Caesars Entertainment, Inc."
        )
        # SIC codes from SEC's submissions API; a company SEC has none for is marked checked.
        sics = dict(session.execute(select(Issuer.cik, Issuer.sic)).all())
        assert sics["0001590895"] == "7011"
        assert "" in sics.values()
        assert None not in {sics[cik] for cik in sics if cik != "0001415404"}
        quarters = {
            q.quarter: q for q in session.scalars(select(Quarter13F).order_by(Quarter13F.quarter))
        }
    assert quarters[Q2].cusips_at is not None

    # Nothing pending: the next run asks OpenFIGI nothing, and the 13(f) list isn't checked
    # again within a week.
    again = run_mapping(ctx, figi)
    assert len(figi.requests) == 1
    assert fake_sec.requests.count(LIST_PAGE) == 1
    assert again.stats.get("sic_looked_up", 0) == 0
    assert again.stats.get("cusip_quarters_collected", 0) == 0


def test_links_follow_securities(ctx: SecContext, figi: FakeFigi) -> None:
    run_mapping(ctx, figi)
    caesars = mappings(ctx)[CAESARS]
    with ctx.sessions() as session:
        session.execute(
            Quarter13F.__table__.update().values(dirty_at=None, rebuilt_at=None)  # quiet
        )
        security = Security(ticker="CZR", issuer_id=caesars.issuer_id, ticker_source="test")
        other = Security(ticker="ABVX", issuer_id=None, ticker_source="test")
        session.add_all([security, other])
        session.flush()
        assert mapping.relink(session) == 1  # ABVX's security has no company: not linked
        session.commit()
        assert session.get(CusipMap, CAESARS).security_id == security.id
        assert session.get(CusipMap, ABIVAX).security_id is None
        dirty = set(
            session.scalars(select(Quarter13F.quarter).where(Quarter13F.dirty_at.is_not(None)))
        )
        assert dirty == {Q2, date(2026, 9, 30)}

        # The ticker moves to another company: the link no longer checks out.
        session.get(Security, security.id).issuer_id = None
        assert mapping.relink(session) == 1
        session.commit()
        assert session.get(CusipMap, CAESARS).security_id is None


def test_overrides_win_and_survive_remapping(ctx: SecContext, figi: FakeFigi) -> None:
    run_mapping(ctx, figi)
    with ctx.sessions() as session:
        session.add(CusipOverride(cusip=OPTIMUM, ticker="optu", note="checked by hand"))
        session.commit()
    run_mapping(ctx, figi, cusips=[OPTIMUM, CAESARS])
    found = mappings(ctx)
    assert (found[OPTIMUM].source, found[OPTIMUM].confidence) == ("manual", "high")
    assert cik_of(ctx, found[OPTIMUM].issuer_id) == "0001702780"
    # Looked up again on request; the override is not.
    assert figi.requests[-1] == [CAESARS]


def test_time_limit_leaves_the_rest_for_the_next_run(ctx: SecContext, figi: FakeFigi) -> None:
    run = run_mapping(ctx, figi, minutes=0)
    assert figi.requests == []
    assert "time limit" in run.stats["stopped"]
    assert {row.status for row in mappings(ctx).values()} >= {"pending"}
    run_mapping(ctx, figi)
    assert "pending" not in {row.status for row in mappings(ctx).values()}


def test_not_found_is_asked_again_on_request(ctx: SecContext, figi: FakeFigi) -> None:
    run_mapping(ctx, figi)
    with ctx.sessions() as session:
        session.get(CusipMap, OPTIMUM).status = "not_found"  # as if no name had matched
        session.commit()
    run_mapping(ctx, figi)
    assert len(figi.requests) == 1
    run_mapping(ctx, figi, retry_not_found=True)
    assert figi.requests[-1] == [OPTIMUM]


def test_new_filings_are_collected_again(ctx: SecContext, figi: FakeFigi) -> None:
    run_mapping(ctx, figi)
    with ctx.sessions() as session:
        load_filings(
            session,
            [parse_13f_submission(form13f_submission("0001483234-26-000006"))],
        )
        session.commit()
    run = run_mapping(ctx, figi)
    assert run.stats["cusip_quarters_collected"] >= 1
    assert len(mappings(ctx)) > 7


def test_ticker_as_of(ctx: SecContext) -> None:
    from carney.sources.identifiers.tickers import ticker_as_of

    with ctx.sessions() as session:
        issuer = Issuer(cik="0000000777", name="Renamed Inc", name_as_of=date(2024, 1, 1))
        session.add(issuer)
        session.flush()
        for ticker, first, last in (
            ("OLD", date(2020, 1, 1), date(2022, 6, 30)),
            ("NEW", date(2022, 7, 1), date(2026, 9, 1)),
        ):
            session.add(
                IssuerTicker(
                    issuer_id=issuer.id,
                    ticker=ticker,
                    source="form345",
                    first_seen=first,
                    last_seen=last,
                )
            )
        session.flush()
        assert ticker_as_of(session, issuer.id, date(2021, 3, 1)) == "OLD"
        assert ticker_as_of(session, issuer.id, date(2024, 3, 1)) == "NEW"
        assert ticker_as_of(session, issuer.id, date(2019, 3, 1)) == "OLD"
        assert ticker_as_of(session, issuer.id, date(2027, 3, 1)) == "NEW"
        assert ticker_as_of(session, -1, date(2024, 3, 1)) is None
