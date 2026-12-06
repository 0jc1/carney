from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from carney.config import ConfigError, SecSettings, Settings


@pytest.mark.parametrize(
    ("user_agent", "problem"),
    [
        ("", "not set"),
        ("carney research bot", "email"),
        ("Jane Doe jane@example.com", "example email"),
        ("Jane Doe jane@example.org", "example email"),
    ],
)
def test_user_agent_must_name_a_real_contact(user_agent: str, problem: str) -> None:
    sec = SecSettings(user_agent=user_agent)
    reason = sec.user_agent_problem()
    assert reason is not None
    assert problem in reason
    with pytest.raises(ConfigError):
        sec.require_user_agent()


def test_valid_user_agent_is_returned_stripped() -> None:
    sec = SecSettings(user_agent="  Jane Doe jane.doe@fastmail.net ")
    assert sec.user_agent_problem() is None
    assert sec.require_user_agent() == "Jane Doe jane.doe@fastmail.net"


@pytest.mark.parametrize("rate", [0, -1, 9.5, 10, 50])
def test_sec_rate_limit_is_capped(rate: float) -> None:
    with pytest.raises(ValidationError):
        SecSettings(rate_limit=rate)


def test_sec_rate_limit_default_and_cap_accepted() -> None:
    assert SecSettings().rate_limit == 6
    assert SecSettings(rate_limit=9).rate_limit == 9


def test_exposed_ui_requires_password() -> None:
    with pytest.raises(ValidationError, match="password_hash"):
        Settings(_env_file=None, server={"host": "0.0.0.0"})
    with pytest.raises(ValidationError, match="password_hash"):
        Settings(_env_file=None, server={"host": "0.0.0.0", "published_address": "192.168.1.5"})


def test_docker_style_listen_all_but_publish_on_loopback_needs_no_password() -> None:
    s = Settings(_env_file=None, server={"host": "0.0.0.0", "published_address": "127.0.0.1"})
    assert not s.server.is_exposed


def test_exposed_with_password_is_accepted() -> None:
    s = Settings(_env_file=None, server={"host": "0.0.0.0", "password_hash": "scrypt$x"})
    assert s.server.is_exposed
    assert "scrypt" not in repr(s)  # secrets never appear in reprs or logs (NF-S2)


def test_toml_file_and_env_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "carney.toml"
    config.write_text(
        '[sec]\nuser_agent = "From File file@carney.invalid"\nrate_limit = 4\n'
        '[prices]\nbenchmarks = ["SPY"]\n'
    )
    monkeypatch.setenv("CARNEY_CONFIG", str(config))
    monkeypatch.setenv("CARNEY_SEC__RATE_LIMIT", "5")
    s = Settings(_env_file=None)
    assert s.sec.user_agent == "From File file@carney.invalid"
    assert s.sec.rate_limit == 5  # environment beats the file
    assert s.prices.benchmarks == ["SPY"]


def test_missing_explicit_config_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CARNEY_CONFIG", str(tmp_path / "nope.toml"))
    with pytest.raises(ConfigError, match="does not exist"):
        Settings(_env_file=None)


def test_unknown_schedule_timezone_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Settings(_env_file=None, schedules={"timezone": "Mars/Olympus"})
