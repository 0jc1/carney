"""Tiingo end-of-day prices (DS-9): needs a free API key.

Tiingo publishes prices and volume as traded, with each day's dividend and split factor, which is
exactly what carney stores. The key is sent in a header, never in the URL, so it stays out of logs.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx

from carney.net.ratelimit import RateLimiter
from carney.sources.prices.base import (
    Action,
    Bar,
    History,
    NoPriceDataError,
    ProviderError,
    QuotaExceededError,
)

logger = logging.getLogger(__name__)

NAME = "tiingo"
BASE_URL = "https://api.tiingo.com/tiingo/daily"
_ATTEMPTS = 3


def _float(value: Any) -> float | None:
    return None if value is None else float(value)


def history_from_json(rows: list[dict[str, Any]]) -> History:
    history = History(provider=NAME)
    for row in rows:
        d = date.fromisoformat(str(row["date"])[:10])
        close = _float(row.get("close"))
        if close is None:
            continue
        volume = row.get("volume")
        history.bars.append(
            Bar(
                date=d,
                open=_float(row.get("open")),
                high=_float(row.get("high")),
                low=_float(row.get("low")),
                close=close,
                volume=None if volume is None else round(float(volume)),
            )
        )
        split = _float(row.get("splitFactor"))
        if split and split > 0 and abs(split - 1.0) > 1e-9:
            history.actions.append(Action(d, "split", split))
        dividend = _float(row.get("divCash"))
        if dividend and dividend > 0:
            history.actions.append(Action(d, "dividend", dividend))
    history.bars.sort(key=lambda b: b.date)
    history.actions.sort(key=lambda a: (a.date, a.kind))
    return history


class TiingoProvider:
    name = NAME

    def __init__(
        self,
        api_key: str,
        limiter: RateLimiter,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limiter = limiter
        self._sleep = sleep
        self._client = httpx.Client(
            headers={
                "Authorization": f"Token {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "carney (self-hosted)",
            },
            timeout=30.0,
            transport=transport,
        )

    def fetch(self, ticker: str, start: date, end: date) -> History:
        url = f"{BASE_URL}/{quote(ticker.lower(), safe='')}/prices"
        params = {"startDate": start.isoformat(), "endDate": end.isoformat(), "format": "json"}
        last_error = ""
        for attempt in range(_ATTEMPTS):
            self.limiter.acquire()
            try:
                response = self._client.get(url, params=params)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self._sleep(2.0 * 2**attempt)
                continue
            if response.status_code == 404:
                raise NoPriceDataError(f"{ticker}: not found at Tiingo")
            if response.status_code in (401, 403):
                raise ProviderError(f"tiingo refused the API key (HTTP {response.status_code})")
            if response.status_code == 429:
                raise QuotaExceededError("tiingo: request quota used up (HTTP 429)")
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                self._sleep(5.0 * 2**attempt)
                continue
            if response.status_code != 200:
                raise ProviderError(f"tiingo {ticker}: HTTP {response.status_code}")
            rows = response.json()
            if not isinstance(rows, list):
                raise ProviderError(f"tiingo {ticker}: unexpected response")
            history = history_from_json(rows)
            if not history.bars:
                raise NoPriceDataError(f"{ticker}: no prices from {start} to {end}")
            return history
        raise ProviderError(f"tiingo {ticker}: {last_error}")

    def close(self) -> None:
        self._client.close()
