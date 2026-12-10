from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from carney.config import ConfigError, Settings
from carney.net.ratelimit import LocalRateLimiter, PostgresRateLimiter
from carney.net.sec import ResponseTooLargeError, SecClient, SecHttpError
from tests.support import VALID_UA


class FakeLimiter:
    def __init__(self) -> None:
        self.acquired = 0
        self.penalties: list[float] = []

    def acquire(self) -> None:
        self.acquired += 1

    def penalize(self, seconds: float) -> None:
        self.penalties.append(seconds)


Handler = Callable[[httpx.Request], httpx.Response]


def make_client(
    handler: Handler, *, max_attempts: int = 3
) -> tuple[SecClient, FakeLimiter, list[float]]:
    limiter = FakeLimiter()
    sleeps: list[float] = []
    client = SecClient(
        VALID_UA,
        limiter,
        transport=httpx.MockTransport(handler),
        max_attempts=max_attempts,
        backoff_base=1,
        backoff_max=8,
        sleep=sleeps.append,
    )
    return client, limiter, sleeps


def sequence(*responses: httpx.Response | Exception) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    pending = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = pending.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler, seen


def test_get_sends_user_agent_through_the_limiter() -> None:
    handler, seen = sequence(httpx.Response(200, content=b"hello", headers={"content-type": "t"}))
    client, limiter, sleeps = make_client(handler)
    fetched = client.get("https://www.sec.gov/x")
    assert fetched is not None
    assert (fetched.content, fetched.content_type) == (b"hello", "t")
    assert seen[0].headers["user-agent"] == VALID_UA
    assert "gzip" in seen[0].headers["accept-encoding"]
    assert (limiter.acquired, client.requests_sent, sleeps) == (1, 1, [])


def test_not_found_is_none() -> None:
    handler, _ = sequence(httpx.Response(404))
    client, _, _ = make_client(handler)
    assert client.get("https://www.sec.gov/missing") is None


# What EDGAR's archive sends for a file that does not exist, e.g. a daily index not yet
# published (seen 2026-12-10).
MISSING_403 = httpx.Response(
    403,
    content=b'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code>'
    b"<Message>Access Denied</Message><RequestId>6SCG1D0SDAS37AZ9</RequestId></Error>",
    headers={"content-type": "application/xml"},
)


def test_a_missing_archive_file_is_none_without_backing_off() -> None:
    handler, seen = sequence(MISSING_403)
    client, limiter, sleeps = make_client(handler)
    assert client.get("https://www.sec.gov/Archives/edgar/daily-index/x.idx") is None
    assert (len(seen), limiter.penalties, sleeps) == (1, [], [])


def test_a_missing_archive_file_is_none_for_downloads(tmp_path: Path) -> None:
    handler, _ = sequence(MISSING_403)
    client, limiter, _ = make_client(handler)
    assert client.download("https://www.sec.gov/x.zip", tmp_path / "x.zip") is None
    assert limiter.penalties == []


@pytest.mark.parametrize(
    "response",
    [
        # The SEC's block page.
        httpx.Response(
            403,
            content=b"<html><h1>Your Request Originates from an Undeclared Automated Tool</h1>",
            headers={"content-type": "text/html"},
        ),
        # XML, but not the archive's missing-file error.
        httpx.Response(
            403,
            content=b"<Error><Code>Throttled</Code></Error>",
            headers={"content-type": "application/xml"},
        ),
        # Too long to be the short error document.
        httpx.Response(
            403,
            content=b"<Code>AccessDenied</Code>" + b" " * 5000,
            headers={"content-type": "application/xml"},
        ),
    ],
)
def test_other_403s_still_back_off(response: httpx.Response) -> None:
    handler, seen = sequence(response, httpx.Response(200))
    client, limiter, _ = make_client(handler)
    assert client.get("https://www.sec.gov/x") is not None
    assert (len(seen), limiter.penalties) == (2, [60.0])


def test_rate_limit_responses_back_off_everyone_and_retry() -> None:
    handler, seen = sequence(httpx.Response(429), httpx.Response(403), httpx.Response(200))
    client, limiter, sleeps = make_client(handler)
    assert client.get("https://www.sec.gov/x") is not None
    assert len(seen) == 3
    assert limiter.penalties == [30.0, 60.0]
    assert limiter.acquired == 3
    assert sleeps == [1, 2]  # exponential backoff between attempts


def test_server_and_network_errors_are_retried() -> None:
    handler, seen = sequence(
        httpx.Response(503), httpx.ConnectError("refused"), httpx.Response(200, content=b"ok")
    )
    client, limiter, _ = make_client(handler)
    fetched = client.get("https://www.sec.gov/x")
    assert fetched is not None
    assert fetched.content == b"ok"
    assert len(seen) == 3
    assert limiter.penalties == []


def test_gives_up_after_max_attempts() -> None:
    handler, seen = sequence(*(httpx.Response(403) for _ in range(3)))
    client, _, sleeps = make_client(handler)
    with pytest.raises(SecHttpError) as info:
        client.get("https://www.sec.gov/x")
    assert info.value.status == 403
    assert len(seen) == 3
    assert len(sleeps) == 2


def test_client_errors_are_not_retried() -> None:
    handler, seen = sequence(httpx.Response(400))
    client, _, _ = make_client(handler)
    with pytest.raises(SecHttpError, match="HTTP 400"):
        client.get("https://www.sec.gov/x")
    assert len(seen) == 1


def test_response_size_limit() -> None:
    handler, seen = sequence(
        httpx.Response(200, content=b"x" * 100),
        httpx.Response(200, content=iter([b"x" * 60, b"x" * 60])),  # streamed, no length
    )
    client, _, _ = make_client(handler)
    with pytest.raises(ResponseTooLargeError):
        client.get("https://www.sec.gov/declared", max_bytes=50)
    with pytest.raises(ResponseTooLargeError):
        client.get("https://www.sec.gov/streamed", max_bytes=100)
    assert len(seen) == 2  # not retried


def test_download_streams_to_disk(tmp_path: Path) -> None:
    body = b"zipdata" * 1000
    handler, _ = sequence(httpx.Response(500), httpx.Response(200, content=body))
    client, _, _ = make_client(handler)
    dest = tmp_path / "sub" / "2024q4.zip"
    result = client.download("https://www.sec.gov/files/2024q4.zip", dest)
    assert result == (hashlib.sha256(body).hexdigest(), len(body))
    assert dest.read_bytes() == body
    assert not list(dest.parent.glob("*.part"))


def test_download_not_found(tmp_path: Path) -> None:
    handler, _ = sequence(httpx.Response(404))
    client, _, _ = make_client(handler)
    assert client.download("https://www.sec.gov/files/none.zip", tmp_path / "none.zip") is None
    assert not (tmp_path / "none.zip").exists()


def test_from_settings_requires_a_user_agent(tmp_path: Path) -> None:
    bad = Settings(_env_file=None, sec={"user_agent": ""})
    with pytest.raises(ConfigError):
        SecClient.from_settings(bad)


def test_from_settings_picks_the_limiter(settings: Settings) -> None:
    with SecClient.from_settings(settings) as client:
        assert isinstance(client.limiter, LocalRateLimiter)
        assert client.limiter.interval == pytest.approx(1 / settings.sec.rate_limit)
    engine = object()
    with SecClient.from_settings(settings, engine=engine) as client:  # type: ignore[arg-type]
        assert isinstance(client.limiter, PostgresRateLimiter)
        assert client.limiter.key == "sec"
