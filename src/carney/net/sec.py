"""The one way carney talks to the SEC (ING-4).

Every request goes through the shared rate limiter, carries the operator's User-Agent, and is
retried with exponential backoff on 403/429/5xx and network errors. A 403 or 429 also pushes the
shared limiter's next slot out, so every carney process backs off together (the SEC answers
excessive traffic with 403 and a temporary block).

EDGAR's archive also answers 403 for a file that does not exist (yet): a daily index before
it is published, for one. That 403 comes from the storage behind the archive, as a short XML
``AccessDenied`` error rather than the SEC's HTML block page, and is read as not found, without
backing off.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from sqlalchemy import Engine
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from carney.config import Settings
from carney.net.ratelimit import LocalRateLimiter, PostgresRateLimiter, RateLimiter

logger = logging.getLogger(__name__)

RATE_LIMITER_KEY = "sec"
#: Largest response read into memory; bigger downloads must use ``download``.
DEFAULT_MAX_BYTES = 200 * 1024 * 1024
_RETRY_STATUSES = {403, 429, 500, 502, 503, 504}
#: Extra pause applied to all processes after the SEC signals overload.
_PUSHBACK_SECONDS = {403: 60.0, 429: 30.0}


class SecHttpError(RuntimeError):
    def __init__(self, url: str, status: int, message: str = "") -> None:
        super().__init__(f"HTTP {status} for {url}{': ' + message if message else ''}")
        self.url = url
        self.status = status


class ResponseTooLargeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fetched:
    url: str
    content: bytes
    content_type: str | None


#: A missing archive file's 403 is a short S3 error document; the SEC's block page is HTML.
_MISSING_MAX_BYTES = 4096


def _is_missing(response: httpx.Response) -> bool:
    """A 404, or the archive's 403 for a file that is not there."""
    if response.status_code == 404:
        return True
    if response.status_code != 403:
        return False
    if "xml" not in (response.headers.get("content-type") or ""):
        return False
    body = b""
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > _MISSING_MAX_BYTES:
            return False
    return b"<Code>AccessDenied</Code>" in body


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, SecHttpError):
        return exc.status in _RETRY_STATUSES
    return isinstance(exc, httpx.TransportError)


class SecClient:
    def __init__(
        self,
        user_agent: str,
        limiter: RateLimiter,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        max_attempts: int = 6,
        backoff_base: float = 5.0,
        backoff_max: float = 600.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limiter = limiter
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self._max_attempts = max_attempts
        self._wait = wait_exponential(multiplier=backoff_base, max=backoff_max)
        self._sleep = sleep
        self.requests_sent = 0

    @classmethod
    def from_settings(cls, settings: Settings, engine: Engine | None = None) -> SecClient:
        user_agent = settings.sec.require_user_agent()
        limiter: RateLimiter
        if engine is not None:
            limiter = PostgresRateLimiter(engine, RATE_LIMITER_KEY, settings.sec.rate_limit)
        else:
            limiter = LocalRateLimiter(settings.sec.rate_limit)
        return cls(user_agent, limiter)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SecClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _retrying(self) -> Retrying:
        def before_sleep(state: RetryCallState) -> None:
            exc = state.outcome.exception() if state.outcome else None
            logger.warning(
                "SEC request failed (%s); retry %d/%d",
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

    def _send_once(self, url: str, max_bytes: int) -> Fetched | None:
        self.limiter.acquire()
        self.requests_sent += 1
        with self._client.stream("GET", url) as response:
            if _is_missing(response):
                return None
            if response.status_code != 200:
                pushback = _PUSHBACK_SECONDS.get(response.status_code)
                if pushback:
                    self.limiter.penalize(pushback)
                raise SecHttpError(url, response.status_code, response.reason_phrase)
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

    def get(self, url: str, *, max_bytes: int = DEFAULT_MAX_BYTES) -> Fetched | None:
        """GET a URL; returns None when it does not exist (404, or the archive's XML 403).
        Raises SecHttpError after exhausting retries."""
        return self._retrying()(self._send_once, url, max_bytes)

    def _download_once(self, url: str, dest: Path) -> tuple[str, int] | None:
        self.limiter.acquire()
        self.requests_sent += 1
        digest = hashlib.sha256()
        size = 0
        tmp = dest.with_suffix(dest.suffix + ".part")
        with self._client.stream("GET", url) as response:
            if _is_missing(response):
                return None
            if response.status_code != 200:
                pushback = _PUSHBACK_SECONDS.get(response.status_code)
                if pushback:
                    self.limiter.penalize(pushback)
                raise SecHttpError(url, response.status_code, response.reason_phrase)
            with tmp.open("wb") as fh:
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    size += len(chunk)
                    fh.write(chunk)
        tmp.replace(dest)
        return digest.hexdigest(), size

    def download(self, url: str, dest: Path) -> tuple[str, int] | None:
        """Stream a large file (e.g. a bulk data set zip) to ``dest``; returns (sha256, size)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        return self._retrying()(self._download_once, url, dest)
