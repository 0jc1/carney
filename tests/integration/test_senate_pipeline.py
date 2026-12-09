"""Senate PTRs end to end against a fake eFD (CG-1, CG-2, CG-4, NF-C2), from hand-made fixtures
(see tests/fixtures/congress/senate/README.md)."""

from __future__ import annotations

import re
from datetime import date

import httpx
import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from carney.db.models import CongressDocument, CongressTxn, Filing, ParseError, Politician
from carney.db.models.congress import PARSED, SENATE, UNPARSED
from carney.ingest.bookkeeping import get_state
from carney.ingest.runs import start_run
from carney.queries.status import SENATE as SENATE_SOURCE
from carney.queries.status import congress_notice
from carney.sources.congress.context import open_congress
from carney.sources.congress.loader import current_rows
from carney.sources.congress.senate import ingest as senate
from carney.sources.congress.senate.efd import BASE_URL, DATA_URL, HOME_URL
from tests.support import CONGRESS_FIXTURES, MEMBERS_URL, FakeSite, members_site

pytestmark = pytest.mark.db

FIXTURES = CONGRESS_FIXTURES / "senate"
TODAY = date(2026, 12, 8)
PTR = f"{BASE_URL}/search/view/ptr/7a3f1c2e-1b2c-4d5e-8f90-1234567890ab/"
AMENDED = f"{BASE_URL}/search/view/ptr/9b8c7d6e-5f4a-4b3c-9d2e-abcdef012345/"
PAPER = f"{BASE_URL}/search/view/paper/0c1d2e3f-4a5b-4c6d-8e7f-0123456789ab/"


def page(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def efd_routes() -> dict:
    def home(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=page("home.html"))
        assert b"prohibition_agreement=1" in request.content
        assert b"csrfmiddlewaretoken=form-token-123" in request.content
        return httpx.Response(
            200,
            content=b"<html>search</html>",
            headers={"set-cookie": "csrftoken=cookie-token-456; Path=/"},
        )

    def data(request: httpx.Request) -> httpx.Response:
        # The search uses the CSRF cookie the agreement set, and asks for PTRs only.
        assert request.headers["x-csrftoken"] == "cookie-token-456"
        assert b"report_types=%5B11%5D" in request.content
        return httpx.Response(200, content=page("search_2026.json"))

    return {
        HOME_URL: home,
        DATA_URL: data,
        PTR: page("ptr_tuberville.html"),
        AMENDED: page("ptr_amendment.html"),
        PAPER: page("paper_scan.html"),
    }


@pytest.fixture
def efd() -> FakeSite:
    return FakeSite(efd_routes())


@pytest.fixture
def ctx(settings, clean_db: Engine, efd: FakeSite):
    settings.congress.members_url = MEMBERS_URL
    with open_congress(
        settings,
        clean_db,
        house=FakeSite().client(),
        senate=efd.client(),
        members=members_site().client(),
    ) as ctx:
        ctx.today_override = TODAY
        yield ctx


def run(ctx, body, kind: str = "daily"):
    with start_run(
        ctx.engine, source=senate.SOURCE, kind=kind, triggered_by="test", params={}
    ) as r:
        body(ctx, r)
    return r


def documents(engine: Engine) -> dict[str, tuple]:
    with Session(engine) as session:
        rows = session.execute(
            select(
                Filing.accession,
                CongressDocument.kind,
                CongressDocument.parse_status,
                CongressDocument.txn_count,
                CongressDocument.pages,
            )
            .join(CongressDocument, CongressDocument.filing_id == Filing.id)
            .where(Filing.source == SENATE)
        ).all()
    return {a[:8]: tuple(rest) for a, *rest in rows}


def test_daily_loads_reports_through_the_terms_page(ctx, efd: FakeSite) -> None:
    r = run(ctx, senate.daily)
    assert (r.stats["queued"], r.stats["parsed"], r.stats["unparsed"]) == (3, 2, 1)
    assert documents(ctx.engine) == {
        "7a3f1c2e": ("electronic", PARSED, 5, None),
        "9b8c7d6e": ("electronic", PARSED, 1, None),
        "0c1d2e3f": ("paper", UNPARSED, 0, 2),
    }
    # The terms page first, then the search, then the reports.
    assert [(q.method, str(q.url)) for q in efd.requests[:3]] == [
        ("GET", HOME_URL),
        ("POST", HOME_URL),
        ("POST", DATA_URL),
    ]
    with Session(ctx.engine) as session:
        filing = session.scalar(select(Filing).where(Filing.url == PTR))
        assert (filing.form_type, filing.filed_date, filing.public_date, filing.accepted_at) == (
            "PTR",
            date(2026, 11, 24),
            date(2026, 11, 24),
            None,
        )
        # The senator is matched to his member row.
        tuberville = session.scalar(
            select(Politician)
            .join(CongressDocument, CongressDocument.politician_id == Politician.id)
            .where(CongressDocument.filing_id == filing.id)
        )
        assert (tuberville.bioguide_id, tuberville.chamber) == ("T000278", "senate")
        lags = session.scalars(
            select(CongressTxn.lag_days)
            .where(CongressTxn.filing_id == filing.id)
            .order_by(CongressTxn.row_no)
        ).all()
        assert lags == [21, 20, 19, 18, 17]
        # The amended report's row is marked amended (nothing earlier to supersede here).
        amended = session.scalars(
            select(CongressTxn.filing_status).join(Filing).where(Filing.url == AMENDED)
        ).all()
        assert amended == ["amended"]
        assert session.scalar(select(func.count()).select_from(CongressTxn).where(*current_rows()))
        assert get_state(session, senate.SOURCE, "access")["ok"] is True
        assert get_state(session, senate.SOURCE, "searched") == {"through": "2026-12-08"}
        assert congress_notice(session, SENATE_SOURCE, enabled=True) is None


def test_running_again_searches_from_the_last_search(ctx, efd: FakeSite) -> None:
    run(ctx, senate.daily)
    before = len(efd.requests)
    r = run(ctx, senate.daily)
    assert r.stats["queued"] == 0
    search = efd.requests[before + 2]
    # A week back from the last search.
    assert b"submitted_start_date=12%2F01%2F2026" in search.content
    # Nothing is fetched again.
    assert [str(q.url) for q in efd.requests[before + 3 :]] == []


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        (HOME_URL, 403),
        (HOME_URL, page("challenge.html")),
        (DATA_URL, 403),
        (DATA_URL, b"<html>please agree to the terms</html>"),
        (PTR, 403),
    ],
)
def test_a_refusal_turns_the_source_off_and_says_why(ctx, efd: FakeSite, route, answer) -> None:
    efd.routes[route] = answer
    r = run(ctx, senate.daily)  # the run itself succeeds: the status page shows why it's off
    with Session(ctx.engine) as session:
        access = get_state(session, senate.SOURCE, "access")
        assert access["ok"] is False
        notice = congress_notice(session, SENATE_SOURCE, enabled=True)
        # Dated when the refusal was recorded (the clock, not the test date).
        assert re.match(r"Off since \d{4}-\d{2}-\d{2}: ", notice)
        assert "doesn't work around" in notice
        # Nothing is recorded against a report for the site's refusal.
        assert session.scalar(select(func.count()).select_from(ParseError)) == 0
    # It stopped at the refusal: no further requests, and none retried.
    refused = [i for i, q in enumerate(efd.requests) if str(q.url) == route]
    assert refused[-1] == len(efd.requests) - 1
    assert "senate_off" in r.stats


def test_it_asks_again_the_next_day(ctx, efd: FakeSite) -> None:
    efd.routes[HOME_URL] = 403
    run(ctx, senate.daily)
    efd.routes.update(efd_routes())
    run(ctx, senate.daily)
    with Session(ctx.engine) as session:
        assert get_state(session, senate.SOURCE, "access")["ok"] is True
    assert len(documents(ctx.engine)) == 3


def test_off_in_settings(ctx) -> None:
    with Session(ctx.engine) as session:
        assert "congress.senate" in congress_notice(session, SENATE_SOURCE, enabled=False)


def test_reparse_makes_no_requests(ctx, efd: FakeSite) -> None:
    run(ctx, senate.daily)
    before = len(efd.requests)
    r = run(
        ctx,
        lambda c, r: senate.reparse(
            c, r, failed=False, outdated=False, accessions=["7a3f1c2e1b2c4d5e8f901234567890ab"]
        ),
        "reparse",
    )
    assert r.stats["reparsed"] == 1
    assert len(efd.requests) == before
