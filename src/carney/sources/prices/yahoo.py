"""Yahoo Finance through ``yfinance`` (DS-9): free, no key, unofficial.

Yahoo publishes open, high, low, close and volume adjusted for splits (not dividends), and
dividends adjusted for splits too. They are converted back to values as traded using the splits
in the same response. A window always runs to today, so every split after its first day is in it.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from carney.net.ratelimit import RateLimiter
from carney.sources.prices.base import (
    Action,
    Bar,
    History,
    NoPriceDataError,
    ProviderError,
    QuotaExceededError,
    round_price,
    split_factors,
)

if TYPE_CHECKING:
    import pandas as pd

logger = logging.getLogger(__name__)

NAME = "yahoo"
#: Rate-limit answers make every carney process wait this long, doubling per retry.
_PENALTY_SECONDS = 60.0
_ATTEMPTS = 4


def yahoo_symbol(ticker: str) -> str:
    """SEC style (BRK-B) is Yahoo's style too; dots are written as dashes."""
    return ticker.replace(".", "-")


def _number(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else number


def _status_code(exc: Exception) -> int | None:
    """The HTTP status behind a yfinance error, when it says."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return status
    match = re.search(r"HTTP Error (\d{3})", str(exc))
    return int(match.group(1)) if match else None


def history_from_frame(frame: pd.DataFrame) -> History:
    """Convert yfinance's ``history(auto_adjust=False, actions=True)`` frame."""
    history = History(provider=NAME)
    if frame.empty:
        return history
    dates = [ts.date() for ts in frame.index]
    actions: list[Action] = []
    splits = frame.get("Stock Splits")
    dividends = frame.get("Dividends")
    for i, d in enumerate(dates):
        ratio = _number(splits.iloc[i]) if splits is not None else None
        if ratio and ratio > 0:
            actions.append(Action(d, "split", ratio))
    factors = split_factors(dates, actions)
    for i, d in enumerate(dates):
        amount = _number(dividends.iloc[i]) if dividends is not None else None
        if amount and amount > 0:
            actions.append(Action(d, "dividend", round(amount * factors[i], 6)))
    for i, d in enumerate(dates):
        row = frame.iloc[i]
        close = _number(row.get("Close"))
        if close is None:
            continue  # a row carrying only a dividend or split
        f = factors[i]

        def raw(column: str, f: float = f, row: Any = row) -> float | None:
            value = _number(row.get(column))
            return None if value is None else round_price(value * f)

        volume = _number(row.get("Volume"))
        history.bars.append(
            Bar(
                date=d,
                open=raw("Open"),
                high=raw("High"),
                low=raw("Low"),
                close=round_price(close * f),
                volume=None if volume is None else round(volume / f),
            )
        )
    history.actions = sorted(actions, key=lambda a: (a.date, a.kind))
    return history


class YahooProvider:
    name = NAME

    def __init__(
        self,
        limiter: RateLimiter,
        *,
        cache_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        import yfinance as yf

        # Raise errors instead of logging them, so "no such ticker" and "try later" can be told
        # apart; keep yfinance's timezone cache in carney's data directory.
        yf.config.debug.hide_exceptions = False
        if cache_dir is not None:
            cache_dir.mkdir(parents=True, exist_ok=True)
            yf.set_tz_cache_location(str(cache_dir))
        self._yf = yf
        self.limiter = limiter
        self._sleep = sleep

    def fetch(self, ticker: str, start: date, end: date) -> History:
        from yfinance.exceptions import (
            YFPricesMissingError,
            YFRateLimitError,
            YFTickerMissingError,
            YFTzMissingError,
        )

        symbol = yahoo_symbol(ticker)
        last_error: Exception | None = None
        for attempt in range(_ATTEMPTS):
            self.limiter.acquire()
            try:
                frame = self._yf.Ticker(symbol).history(
                    start=start.isoformat(),
                    end=(end + timedelta(days=1)).isoformat(),
                    interval="1d",
                    auto_adjust=False,
                    actions=True,
                    repair=False,
                    timeout=30,
                )
            except YFRateLimitError as exc:
                last_error = exc
                self.limiter.penalize(_PENALTY_SECONDS * 2**attempt)
                logger.warning("yahoo rate limit for %s; backing off", symbol)
                continue
            except (YFTzMissingError, YFTickerMissingError, YFPricesMissingError) as exc:
                raise NoPriceDataError(f"{symbol}: {exc}") from exc
            except Exception as exc:
                if _status_code(exc) == 404:
                    raise NoPriceDataError(f"{symbol}: not found at Yahoo") from exc
                last_error = exc
                logger.warning("yahoo error for %s (attempt %d): %s", symbol, attempt + 1, exc)
                self._sleep(2.0 * 2**attempt)
                continue
            history = history_from_frame(frame)
            history.bars = [b for b in history.bars if start <= b.date <= end]
            history.actions = [a for a in history.actions if start <= a.date <= end]
            if not history.bars:
                raise NoPriceDataError(f"{symbol}: no prices from {start} to {end}")
            return history
        message = f"yahoo {symbol}: {type(last_error).__name__}: {last_error}"
        if isinstance(last_error, YFRateLimitError):
            raise QuotaExceededError(message)
        raise ProviderError(message)

    def close(self) -> None:
        pass
