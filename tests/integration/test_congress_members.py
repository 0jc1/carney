"""Members of Congress loaded from congress-legislators (CG-7), and filers matched to them."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from carney.db.models import Politician, PoliticianCommittee, PoliticianTerm, RawDocument
from carney.db.models.congress import HOUSE, SENATE
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.sources.congress import members
from carney.sources.congress.context import open_congress
from carney.sources.congress.members import Filer, MemberIndex, resolve_filer
from tests.support import MEMBERS_URL, FakeSite, members_site

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 8)


@pytest.fixture
def site() -> FakeSite:
    return members_site()


@pytest.fixture
def ctx(settings, clean_db: Engine, site: FakeSite):
    settings.congress.members_url = MEMBERS_URL
    with open_congress(
        settings,
        clean_db,
        house=FakeSite().client(),
        senate=FakeSite().client(),
        members=site.client(),
    ) as ctx:
        ctx.today_override = TODAY
        yield ctx


def _refresh(ctx) -> dict:
    with start_run(
        ctx.engine, source=members.SOURCE, kind="refresh", triggered_by="test", params={}
    ) as run:
        return members.refresh(ctx, run)


def test_members_terms_and_committees_are_loaded(ctx, site: FakeSite) -> None:
    counts = _refresh(ctx)
    assert counts["members"] == 8  # 6 current, 2 historical since 2020 (not Paul Ryan)
    assert site.urls() == [f"{MEMBERS_URL}/{name}" for name in members.FILES]
    with Session(ctx.engine) as session:
        pelosi = session.scalar(select(Politician).where(Politician.bioguide_id == "P000197"))
        assert (pelosi.chamber, pelosi.state, pelosi.district, pelosi.party) == (
            HOUSE,
            "CA",
            11,
            "Democrat",
        )
        assert pelosi.current
        burr = session.scalar(select(Politician).where(Politician.bioguide_id == "B001135"))
        assert (burr.chamber, burr.current, burr.term_end) == (SENATE, False, date(2023, 1, 3))
        assert session.scalar(select(func.count()).select_from(PoliticianTerm)) == counts["terms"]
        seats = session.scalar(select(func.count()).select_from(PoliticianCommittee))
        assert seats == counts["committee_seats"] > 0
        assert get_state(session, members.SOURCE, "refreshed")["on"] == TODAY.isoformat()
        # Every file was archived.
        assert session.scalar(select(func.count()).select_from(RawDocument)) == 4


def test_refreshing_again_replaces_terms_and_seats(ctx) -> None:
    first = _refresh(ctx)
    second = _refresh(ctx)
    assert first == second
    with Session(ctx.engine) as session:
        assert session.scalar(select(func.count()).select_from(Politician)) == 8
        assert session.scalar(select(func.count()).select_from(PoliticianTerm)) == first["terms"]


def test_refresh_if_stale(ctx, site: FakeSite) -> None:
    with start_run(
        ctx.engine, source=members.SOURCE, kind="refresh", triggered_by="test", params={}
    ) as run:
        assert members.refresh_if_stale(ctx, run)
        assert not members.refresh_if_stale(ctx, run)
        ctx.today_override = date(2026, 12, 20)
        assert members.refresh_if_stale(ctx, run)
    assert len(site.requests) == 8


def test_filers_match_members_or_get_their_own_row(ctx) -> None:
    _refresh(ctx)
    with Session(ctx.engine) as session:
        index = MemberIndex.load(session)
        allen = resolve_filer(
            session, index, Filer(HOUSE, "Allen", "Richard W.", "GA", 12, date(2026, 3, 31))
        )
        assert session.get(Politician, allen).bioguide_id == "A000372"
        dws = resolve_filer(
            session, index, Filer(HOUSE, "Wasserman Schultz", "Debbie", "FL", 25, date(2024, 5, 1))
        )
        assert session.get(Politician, dws).bioguide_id == "W000797"
        tuberville = resolve_filer(
            session, index, Filer(SENATE, "Tuberville", "Tommy", None, None, date(2022, 5, 1))
        )
        assert session.get(Politician, tuberville).bioguide_id == "T000278"
        # No member: a row of the filer's own, reused for their next report.
        stranger = Filer(HOUSE, "Nobody", "Jane", "ZZ", 1, date(2026, 3, 31))
        first = resolve_filer(session, index, stranger)
        again = resolve_filer(session, index, stranger)
        row = session.get(Politician, first)
        assert first == again
        assert (row.bioguide_id, row.full_name, row.chamber, row.state, row.district) == (
            None,
            "Jane Nobody",
            HOUSE,
            "ZZ",
            1,
        )
        session.rollback()
