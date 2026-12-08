"""HTTP for the Congress sources: the House Clerk, the Senate eFD and congress-legislators.

One client per site, each paced by its own limiter shared through the database. Requests carry a
generic User-Agent: these sites ask for no contact details, and the operator's SEC contact is never
sent anywhere but the SEC.

A 403 is not retried: these sites answer it when they refuse automated access, and carney does not
work around that (NF-C2). The caller decides what a refusal means (the Senate source turns itself
off). 429 and 5xx answers and network errors are retried with backoff.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from sqlalchemy import Engine
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from carney.net.ratelimit import PostgresRateLimiter, RateLimiter
from carney.net.sec import Fetched, ResponseTooLargeError

logger = logging.getLogger(__name__)

USER_AGENT = "carney (self-hosted disclosure tracker)"
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
_RETRY_STATUSES = {429, 500, 502, 503, 504}

__all__ = ["CongressClient", "CongressHttpError", "Fetched", "ResponseTooLargeError"]


class CongressHttpError(RuntimeError):
    def __init__(self, url: str, status: int, message: str = "") -> None:
        super().__init__(f"HTTP {status} for {url}{': ' + message if message else ''}")
        self.url = url
        self.status = status

    @property
    def refused(self) -> bool:
        """The site refused access (403), as opposed to failing."""
        return self.status == 403


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, CongressHttpError):
        return exc.status in _RETRY_STATUSES
    return isinstance(exc, httpx.TransportError)


class CongressClient:
    """GET and form POST to one site, with a cookie jar (the Senate's terms page sets one)."""

    def __init__(
        self,
        limiter: RateLimiter,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        max_attempts: int = 4,
        backoff_base: float = 5.0,
        backoff_max: float = 300.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limiter = limiter
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self._max_attempts = max_attempts
        self._wait = wait_exponential(multiplier=backoff_base, max=backoff_max)
        self._sleep = sleep
        self.requests_sent = 0

    @classmethod
    def for_site(cls, engine: Engine, key: str, rate: float) -> CongressClient:
        return cls(PostgresRateLimiter(engine, key, rate))

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> CongressClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def cookies(self) -> httpx.Cookies:
        return self._client.cookies

    def _retrying(self) -> Retrying:
        def before_sleep(state: RetryCallState) -> None:
            exc = state.outcome.exception() if state.outcome else None
            logger.warning(
                "request failed (%s); retry %d/%d",
                exc,
                state.attempt_number,
                self._max_attempts - 1,
            )

        return Retrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=self._wait,
            retry=retry_if_exception(_retryable),
            sleep=self._sleep,
            before_sleep=before_sleep,
            reraise=True,
        )

    def _send_once(
        self,
        method: str,
        url: str,
        max_bytes: int,
        data: Mapping[str, Any] | None,
        headers: Mapping[str, str] | None,
    ) -> Fetched | None:
        self.limiter.acquire()
        self.requests_sent += 1
        with self._client.stream(method, url, data=data, headers=headers) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                if response.status_code == 429:
                    self.limiter.penalize(30.0)
                raise CongressHttpError(url, response.status_code, response.reason_phrase)
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise ResponseTooLargeError(f"{url} is {declared} bytes (limit {max_bytes})")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ResponseTooLargeError(f"{url} exceeds {max_bytes} bytes")
                chunks.append(chunk)
            return Fetched(
                url=str(response.url),
                content=b"".join(chunks),
                content_type=response.headers.get("content-type"),
            )

    def get(
        self,
        url: str,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        headers: Mapping[str, str] | None = None,
    ) -> Fetched | None:
        """GET a URL; None on 404. Raises CongressHttpError (a 403 at once)."""
        return self._retrying()(self._send_once, "GET", url, max_bytes, None, headers)

    def post(
        self,
        url: str,
        data: Mapping[str, Any],
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        headers: Mapping[str, str] | None = None,
    ) -> Fetched | None:
        """POST a form; None on 404."""
        return self._retrying()(self._send_once, "POST", url, max_bytes, data, headers)
