"""Insider clusters (AN-1): roles from titles, and the cluster rule on synthetic events."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from carney.analytics.clusters import CHIEF, CLUSTER, Buyer, BuyEvent, Rule, find
from carney.analytics.roles import chief_roles

DAY = date(2025, 3, 3)
RULE = Rule(min_insiders=3, min_value=250_000, window_days=30, ceo_cfo_value=100_000)


@pytest.mark.parametrize(
    ("title", "roles"),
    [
        ("Chief Executive Officer", {"ceo"}),
        ("President & CEO", {"ceo"}),
        ("CHIEF FINANCIAL OFFICER", {"cfo"}),
        ("EVP, Chief Financial Officer", {"cfo"}),
        ("Interim CFO", {"cfo"}),
        ("CEO and CFO", {"ceo", "cfo"}),
        ("Co-Chief Executive Officer", {"ceo"}),
        ("Principal Financial Officer", {"cfo"}),
        ("Chairman, President and CEO", {"ceo"}),
        ("Deputy CFO", set()),
        ("Former CEO", set()),
        ("Assistant to the CEO", set()),
        ("Chief Operating Officer", set()),
        ("Chief Accounting Officer", set()),
        ("See Remarks", set()),
        ("CEOX Holdings", set()),
        (None, set()),
    ],
)
def test_chief_roles(title: str | None, roles: set[str]) -> None:
    assert chief_roles(title) == roles


_ids = iter(range(1, 10_000))


def buy(
    days: int,
    *buyers: int | tuple[int, str],
    value: float = 100_000,
    issuer: int = 1,
    accepted: datetime | None = None,
) -> BuyEvent:
    fid = next(_ids)
    people = []
    for b in buyers:
        filer, role = b if isinstance(b, tuple) else (b, None)
        people.append(Buyer(filer, f"P{filer}", frozenset({role}) if role else frozenset()))
    return BuyEvent(
        filing_id=fid,
        accession=f"A{fid}",
        url=None,
        issuer_id=issuer,
        public_date=DAY + timedelta(days=days),
        accepted_at=accepted,
        value=value,
        buyers=tuple(people),
    )


def test_three_insiders_within_the_window_complete_a_cluster() -> None:
    events = [buy(0, 1), buy(10, 2), buy(29, 3)]
    [cluster] = find(events, RULE)
    assert cluster.public_date == DAY + timedelta(days=29)
    assert cluster.first_date == DAY
    assert (cluster.insiders, cluster.value, cluster.trigger) == (3, 300_000, CLUSTER)
    assert [e.accession for e in cluster.events] == [e.accession for e in events]


def test_purchases_outside_the_window_do_not_count() -> None:
    assert find([buy(0, 1), buy(10, 2), buy(30, 3)], RULE) == []


def test_the_same_insider_twice_is_one_insider() -> None:
    assert find([buy(0, 1), buy(1, 1), buy(2, 2)], RULE) == []


def test_enough_insiders_but_too_few_dollars() -> None:
    assert find([buy(0, 1, value=50_000), buy(1, 2, value=50_000), buy(2, 3)], RULE) == []


def test_a_ceo_alone_is_enough() -> None:
    [cluster] = find([buy(0, (1, "ceo"), value=60_000), buy(5, (1, "ceo"), value=60_000)], RULE)
    assert cluster.trigger == CHIEF
    assert cluster.public_date == DAY + timedelta(days=5)
    assert cluster.chiefs == ["P1"]


def test_the_ceo_rule_can_be_turned_off() -> None:
    off = Rule(ceo_cfo_value=0)
    assert find([buy(0, (1, "ceo"), value=10_000_000)], off) == []


def test_both_rules_at_once() -> None:
    [cluster] = find([buy(0, 1), buy(1, 2), buy(2, (3, "cfo"))], RULE)
    assert cluster.trigger == "both"


def test_a_joint_filing_by_two_chiefs_is_split_between_them() -> None:
    assert find([buy(0, (1, "ceo"), (2, "cfo"), value=150_000)], RULE) == []
    assert len(find([buy(0, (1, "ceo"), (2, "cfo"), value=200_000)], RULE)) == 1


def test_no_new_cluster_until_the_window_has_passed() -> None:
    events = [
        buy(0, (1, "ceo"), value=200_000),
        buy(10, (1, "ceo"), value=200_000),
        buy(30, (1, "ceo"), value=200_000),
    ]
    found = find(events, RULE)
    assert [c.public_date for c in found] == [DAY, DAY + timedelta(days=30)]


def test_issuers_are_separate() -> None:
    events = [buy(0, 1, issuer=1), buy(1, 2, issuer=2), buy(2, 3, issuer=1)]
    assert find(events, RULE) == []


def test_filings_without_buyers_are_ignored() -> None:
    assert find([buy(0, value=10_000_000)], Rule(min_insiders=0)) == []


def test_same_day_filings_complete_in_acceptance_order() -> None:
    early = datetime(2025, 3, 5, 14, tzinfo=UTC)
    late = datetime(2025, 3, 5, 20, tzinfo=UTC)
    events = [buy(0, 1), buy(2, 3, accepted=late), buy(2, 2, accepted=early)]
    [cluster] = find(events, RULE)
    assert cluster.accepted_at == late
