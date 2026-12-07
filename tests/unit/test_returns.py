"""Returns after a disclosure: entry timing, horizons, benchmark and summaries."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from carney.analytics.returns import (
    Day,
    Series,
    earliest_entry,
    forward_returns,
    summarize,
)
from carney.sources.sec.edgar import EASTERN


def weekdays(start: date, count: int) -> list[date]:
    days, d = [], start
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def series(start: date, count: int, *, base: float = 100.0, factor: float = 1.0) -> Series:
    """Opens at base + i, closes half a dollar higher; ``adj_close`` scaled by ``factor``."""
    return Series(
        [
            Day(d, base + i, base + i + 0.5, (base + i + 0.5) * factor)
            for i, d in enumerate(weekdays(start, count))
        ]
    )


MONDAY = date(2025, 3, 3)


@pytest.mark.parametrize(
    ("accepted", "expected"),
    [
        (datetime(2025, 3, 3, 8, 0, tzinfo=EASTERN), date(2025, 3, 3)),  # before the open
        (datetime(2025, 3, 3, 9, 30, tzinfo=EASTERN), date(2025, 3, 4)),  # at the open: too late
        (datetime(2025, 3, 3, 16, 30, tzinfo=EASTERN), date(2025, 3, 4)),
        (datetime(2025, 3, 3, 13, 0, tzinfo=UTC), date(2025, 3, 3)),  # 08:00 ET
        (datetime(2025, 3, 4, 2, 0, tzinfo=UTC), date(2025, 3, 4)),  # 21:00 ET on the 3rd
        (None, date(2025, 3, 4)),  # no time: the day after the public date
    ],
)
def test_earliest_entry(accepted: datetime | None, expected: date) -> None:
    assert earliest_entry(MONDAY, accepted) == expected


def test_forward_returns_from_the_entry_open() -> None:
    stock = series(MONDAY, 30)
    bench = series(MONDAY, 30, base=500.0)
    # Disclosed on a Saturday: the first open is Monday the 10th, the sixth bar.
    result = forward_returns(stock, date(2025, 3, 8), benchmark=bench, horizons=(1, 5, 30))
    assert result.status == "ok"
    assert (result.entry_date, result.entry_price) == (date(2025, 3, 10), 105.0)
    one, five, thirty = result.horizons
    assert one.exit_date == date(2025, 3, 10)  # one day: the entry day's own close
    assert one.ret == pytest.approx(105.5 / 105 - 1)
    assert five.exit_date == date(2025, 3, 14)
    assert five.ret == pytest.approx(109.5 / 105 - 1)
    assert five.benchmark == pytest.approx(509.5 / 505 - 1)
    assert five.excess == pytest.approx(five.ret - five.benchmark)
    assert thirty.status == "pending"  # 30 days from the sixth bar: not there yet


def test_entry_open_is_on_the_adjusted_footing() -> None:
    # A dividend later on scales every adjusted price before it by the same factor, so returns
    # are unchanged; the open is scaled with its own day's close.
    plain = forward_returns(series(MONDAY, 10), MONDAY, horizons=(5,))
    scaled = forward_returns(series(MONDAY, 10, factor=0.98), MONDAY, horizons=(5,))
    assert plain.horizons[0].ret == pytest.approx(scaled.horizons[0].ret)
    assert scaled.entry_price == 100.0  # shown as traded


def test_pending_ended_and_no_prices() -> None:
    stock = series(MONDAY, 10)
    last = stock.last_date
    assert last is not None
    # The market goes on but the stock's prices stop: past its end the horizons have ended.
    ended = forward_returns(stock, MONDAY, market_last=last + timedelta(days=30), horizons=(5, 20))
    assert [h.status for h in ended.horizons] == ["ok", "ended"]
    # Prices up to date: the 20-day return just isn't there yet.
    pending = forward_returns(stock, MONDAY, market_last=last, horizons=(5, 20))
    assert [h.status for h in pending.horizons] == ["ok", "pending"]
    # Disclosed after the last bar.
    later = forward_returns(stock, last + timedelta(days=1), market_last=last, horizons=(5,))
    assert (later.status, later.horizons[0].status) == ("pending", "pending")
    gone = forward_returns(stock, last + timedelta(days=1), market_last=last + timedelta(days=60))
    assert gone.status == "no_prices"
    # No trading for weeks after the disclosure: no price a reader could have had.
    gap = Series([stock.days[0], Day(MONDAY + timedelta(days=40), 10, 10, 10)])
    assert forward_returns(gap, MONDAY + timedelta(days=1)).status == "no_prices"
    assert forward_returns(Series([]), MONDAY).status == "no_prices"


def test_benchmark_missing_the_entry_day() -> None:
    stock = series(MONDAY, 10)
    bench = Series([d for d in series(MONDAY, 10, base=500.0).days if d.date != MONDAY])
    result = forward_returns(stock, MONDAY, benchmark=bench, horizons=(5,))
    [five] = result.horizons
    assert five.ret is not None
    assert (five.benchmark, five.excess) == (None, None)


def test_summarize() -> None:
    assert summarize([]).count == 0
    one = summarize([0.1])
    assert (one.count, one.mean, one.median, one.stderr, one.positive) == (1, 0.1, 0.1, None, 1.0)
    s = summarize([0.1, -0.2, 0.4])
    assert s.mean == pytest.approx(0.1)
    assert s.median == pytest.approx(0.1)
    assert s.stderr == pytest.approx(0.3 / 3**0.5)
    assert s.positive == pytest.approx(2 / 3)
