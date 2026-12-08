"""OpenFIGI's mapping API (DS-8): CUSIP -> FIGI, ticker, exchange and security type (ID-1).

The free tier allows 25 requests a minute of 10 CUSIPs each; a free API key allows 25 requests
every 6 seconds of 100 CUSIPs each. Requests are spaced by a limiter shared through the database,
so every carney process stays within one budget, and a 429 pushes it out for all of them.

Requests carry a generic User-Agent: OpenFIGI needs no contact details, and the operator's SEC
contact is never sent anywhere but the SEC.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import Engine

from carney.config import Settings
from carney.net.ratelimit import PostgresRateLimiter, RateLimiter

logger = logging.getLogger(__name__)

URL = "https://api.openfigi.com/v3/mapping"
USER_AGENT = "carney"
RATE_LIMITER_KEY = "openfigi"
#: (jobs per request, requests per second) without and with an API key.
FREE = (10, 25 / 60)
WITH_KEY = (100, 25 / 6)
_RETRY_STATUSES = {429, 500, 502, 503, 504}
_MAX_BACKOFF = 300.0


class OpenFigiError(RuntimeError):
    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(f"OpenFIGI answered HTTP {status}{': ' + message if message else ''}")
        self.status = status


@dataclass(frozen=True)
class FigiAnswer:
    """OpenFIGI's answer for one CUSIP: its listings, or why there are none."""

    cusip: str
    listings: list[dict[str, Any]] = field(default_factory=list)
    #: "No identifier found." and the like.
    warning: str | None = None
    #: The request for this CUSIP was refused (e.g. an invalid identifier).
    error: str | None = None


@dataclass(frozen=True)
class FigiBatch:
    answers: list[FigiAnswer]
    #: The response as received, for the archive (ING-5).
    content: bytes


def parse_answers(cusips: Sequence[str], content: bytes) -> list[FigiAnswer]:
    """OpenFIGI's response: one entry per job, in the order sent."""
    entries = json.loads(content)
    if not isinstance(entries, list) or len(entries) != len(cusips):
        raise OpenFigiError(200, f"expected {len(cusips)} answers, got {type(entries).__name__}")
    answers = []
    for cusip, entry in zip(cusips, entries, strict=True):
        entry = entry if isinstance(entry, dict) else {}
        data = entry.get("data")
        answers.append(
            FigiAnswer(
                cusip=cusip,
                listings=[d for d in data if isinstance(d, dict)] if isinstance(data, list) else [],
                warning=entry.get("warning"),
                error=entry.get("error"),
            )
        )
    return answers


class OpenFigiClient:
    def __init__(
        self,
        limiter: RateLimiter,
        *,
        api_key: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        max_attempts: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
        if api_key:
            headers["X-OPENFIGI-APIKEY"] = api_key
        self.batch_size = (WITH_KEY if api_key else FREE)[0]
        self.has_key = bool(api_key)
        self.limiter = limiter
        self._client = httpx.Client(headers=headers, timeout=timeout, transport=transport)
        self._max_attempts = max_attempts
        self._sleep = sleep
        self.requests_sent = 0

    @classmethod
    def from_settings(cls, settings: Settings, engine: Engine) -> OpenFigiClient:
        key = settings.openfigi.api_key
        rate = (WITH_KEY if key else FREE)[1]
        return cls(
            PostgresRateLimiter(engine, RATE_LIMITER_KEY, rate),
            api_key=key.get_secret_value() if key else None,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OpenFigiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def map_cusips(self, cusips: Sequence[str]) -> FigiBatch:
        """Look up at most ``batch_size`` CUSIPs in one request (retried on 429 and 5xx)."""
        if len(cusips) > self.batch_size:
            raise ValueError(f"at most {self.batch_size} CUSIPs per request")
        jobs = [{"idType": id_type(cusip), "idValue": cusip} for cusip in cusips]
        for attempt in range(1, self._max_attempts + 1):
            self.limiter.acquire()
            self.requests_sent += 1
            try:
                response = self._client.post(URL, json=jobs)
            except httpx.TransportError as exc:
                if attempt == self._max_attempts:
                    raise
                logger.warning("OpenFIGI request failed (%s); retry %d", exc, attempt)
                self._sleep(min(_MAX_BACKOFF, 5.0 * 2**attempt))
                continue
            if response.status_code == 200:
                return FigiBatch(parse_answers(cusips, response.content), response.content)
            if response.status_code not in _RETRY_STATUSES or attempt == self._max_attempts:
                raise OpenFigiError(response.status_code, response.text[:200])
            wait = _reset_seconds(response) if response.status_code == 429 else None
            wait = wait or min(_MAX_BACKOFF, 5.0 * 2**attempt)
            if response.status_code == 429:
                self.limiter.penalize(wait)
            logger.warning(
                "OpenFIGI answered %d; waiting %.0f s (retry %d)",
                response.status_code,
                wait,
                attempt,
            )
            self._sleep(wait)
        raise AssertionError("unreachable")


def id_type(cusip: str) -> str:
    """OpenFIGI's identifier type: CUSIPs of non-US issuers (CINS numbers) start with a letter
    and are not found as ``ID_CUSIP``."""
    return "ID_CINS" if cusip[:1].isalpha() else "ID_CUSIP"


def _reset_seconds(response: httpx.Response) -> float | None:
    """Seconds until the rate-limit window resets, from OpenFIGI's ``ratelimit-reset``."""
    raw = response.headers.get("ratelimit-reset") or response.headers.get("retry-after")
    try:
        return min(_MAX_BACKOFF, max(1.0, float(raw))) if raw else None
    except ValueError:
        return None
