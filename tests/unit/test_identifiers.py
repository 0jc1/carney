"""Name checks, OpenFIGI listing choice and the OpenFIGI client (ID-1)."""

from __future__ import annotations

import httpx
import pytest

from carney.net.openfigi import OpenFigiClient, OpenFigiError, parse_answers
from carney.sources.identifiers.figi import pick_listing
from carney.sources.identifiers.names import name_key, names_agree
from tests.support import FakeFigi, figi_listing


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("INTL BUSINESS MACHS", "INTERNATIONAL BUSINESS MACHINES CORP"),
        ("APPLE INC", "Apple Inc."),
        ("AT&T INC", "AT&T Inc."),
        ("BERKSHIRE HATHAWAY INC DEL", "BERKSHIRE HATHAWAY INC"),
        ("THE TRADE DESK INC", "Trade Desk, Inc."),
        ("ISHARES TR", "iShares Trust"),
        ("ECHOSTAR CORP", "ECHOSTAR CORP-A"),
    ],
)
def test_names_that_agree(a: str, b: str) -> None:
    assert names_agree(a, b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("META PLATFORMS INC", "Roundhill Ball Metaverse ETF"),
        ("MICROSOFT CORP", "MICROCHIP TECHNOLOGY INC"),
        ("AT&T INC", "ATLAS CORP"),
        ("APPLE INC", None),
    ],
)
def test_names_that_disagree(a: str, b: str | None) -> None:
    assert not names_agree(a, b)


def test_name_keys() -> None:
    assert name_key("INTL BUSINESS MACHS") == name_key("International Business Machines Corp.")
    assert name_key("JPMORGAN CHASE & CO") == "JPMORGAN CHASE"
    assert name_key("APPLE INC") != name_key("APPLE HOSPITALITY REIT INC")


def test_composite_listing_wins() -> None:
    listing = pick_listing(
        [figi_listing("BRK/B", "UN"), figi_listing("BRK/B", "US"), figi_listing("BRKB", "GR")]
    )
    assert listing is not None
    assert (listing.ticker, listing.exchange) == ("BRK-B", "US")


def test_us_exchange_without_composite() -> None:
    listing = pick_listing([figi_listing("XYZ", "GR"), figi_listing("XYZF", "PQ")])
    assert listing is not None
    assert (listing.ticker, listing.exchange) == ("XYZF", "PQ")


def test_no_us_equity_listing() -> None:
    bond = pick_listing([figi_listing("T 2 1/4 05/15/41", "", sector="Govt")])
    assert bond is not None
    assert (bond.ticker, bond.market_sector, bond.delisted) == (None, "Govt", False)
    foreign = pick_listing([figi_listing("ABC", "LN")])
    assert foreign is not None
    assert foreign.ticker is None
    delisted = pick_listing([figi_listing("1418437D")])
    assert delisted is not None
    assert (delisted.ticker, delisted.delisted) == (None, True)
    assert pick_listing([]) is None


def test_answers_must_match_the_jobs() -> None:
    answers = parse_answers(
        ["A", "B", "C"],
        b'[{"data": [{"ticker": "X"}]}, {"warning": "No identifier found."}, {"error": "bad"}]',
    )
    assert [len(a.listings) for a in answers] == [1, 0, 0]
    assert (answers[1].warning, answers[2].error) == ("No identifier found.", "bad")
    with pytest.raises(OpenFigiError):
        parse_answers(["A", "B"], b'[{"data": []}]')


def test_foreign_issuers_are_cins() -> None:
    figi = FakeFigi()
    figi.client().map_cusips(["G54950103", "037833100"])
    assert figi.id_types == ["ID_CINS", "ID_CUSIP"]


def test_batch_size_and_key() -> None:
    figi = FakeFigi()
    free = figi.client()
    assert free.batch_size == 10
    with pytest.raises(ValueError, match="at most 10"):
        free.map_cusips(["037833100"] * 11)
    keyed = figi.client(api_key="k")
    assert keyed.batch_size == 100
    keyed.map_cusips(["037833100"])
    assert figi.headers[-1]["x-openfigi-apikey"] == "k"
    free.map_cusips(["037833100"])
    assert "x-openfigi-apikey" not in figi.headers[-1]
    assert figi.headers[-1]["user-agent"] == "carney"


class Limiter:
    def __init__(self) -> None:
        self.penalties: list[float] = []

    def acquire(self) -> None:
        pass

    def penalize(self, seconds: float) -> None:
        self.penalties.append(seconds)


def test_429_waits_for_the_window_and_holds_everyone_back() -> None:
    responses = iter(
        [
            httpx.Response(429, headers={"ratelimit-reset": "12"}),
            httpx.Response(200, json=[{"warning": "No identifier found."}]),
        ]
    )
    slept: list[float] = []
    limiter = Limiter()
    client = OpenFigiClient(
        limiter,
        transport=httpx.MockTransport(lambda request: next(responses)),
        sleep=slept.append,
    )
    [answer] = client.map_cusips(["037833100"]).answers
    assert answer.warning == "No identifier found."
    assert (limiter.penalties, slept, client.requests_sent) == ([12.0], [12.0], 2)


def test_other_errors_are_not_retried() -> None:
    client = OpenFigiClient(
        Limiter(), transport=httpx.MockTransport(lambda request: httpx.Response(401))
    )
    with pytest.raises(OpenFigiError, match="401"):
        client.map_cusips(["037833100"])
    assert client.requests_sent == 1


def test_13f_list() -> None:
    from carney.sources.identifiers.list13f import latest_list, parse_list
    from tests.support import SEC_FIXTURES

    listed = {
        s.cusip: s for s in parse_list((SEC_FIXTURES / "13flist2026q3_subset.txt").read_bytes())
    }
    apple = listed["037833100"]
    assert (apple.name, apple.title_of_class, apple.has_options, apple.change) == (
        "APPLE INC",
        "COM",
        True,
        None,
    )
    assert listed["86800UAF1"].title_of_class == "NOTE 6/1"
    assert listed["F70289107"].change == "added"
    assert listed["G0131Y100"].change == "deleted"
    # Options have CUSIPs of their own; 13F reports use the underlying's.
    assert "00768Y908" not in listed
    assert "00768Y438" in listed
    older = parse_list((SEC_FIXTURES / "13flist2020q1_subset.txt").read_bytes())
    assert [s.cusip for s in older] == ["B38564108", "C0534LAA3", "C10268AC1"]
    assert older[1].change == "deleted"

    page = (
        '<a href="/files/investment/13flist2026q2-txt.txt">2</a>'
        '<a href="/files/investment/13flist2026q3.pdf">3</a>'
        '<a href="/files/investment/13flist2026q3.txt">3</a>'
        '<a href="/files/investment/13flist2020q1.txt">old</a>'
    )
    newest = latest_list(page)
    assert newest is not None
    assert (newest.label, newest.url) == (
        "2026q3",
        "https://www.sec.gov/files/investment/13flist2026q3.txt",
    )
    assert latest_list("<p>moved</p>") is None


def test_preferreds_and_long_exchange_codes() -> None:
    listing = pick_listing(
        [
            figi_listing("GOOGL/P", "NASDAQ/NGS", sector="Pfd", security_type="Preferred Stock"),
            figi_listing("GOOGL/P", "US", sector="Pfd", security_type="Preferred Stock"),
        ]
    )
    assert listing is not None
    assert (listing.ticker, listing.exchange, listing.security_type) == (
        "GOOGL-P",
        "US",
        "Preferred Stock",
    )


def test_sic_from_submissions_and_sectors() -> None:
    from carney.sources.identifiers.sic import UNCLASSIFIED, parse_submissions, sector

    assert parse_submissions(b'{"sic": "3571", "sicDescription": "Electronic Computers"}') == (
        "3571",
        "Electronic Computers",
    )
    assert parse_submissions(b'{"sic": "100", "sicDescription": "Agri"}') == ("0100", "Agri")
    # Funds and trusts often have none: stored empty, so they aren't asked about again.
    assert parse_submissions(b'{"sic": "", "sicDescription": ""}') == ("", None)
    assert parse_submissions(b"[]") == ("", None)
    assert sector("3674") == "Electronic Equipment and Semiconductors"
    assert sector("7372") == "Business Services and Software"
    assert sector("") == sector(None) == sector("0000") == UNCLASSIFIED
