"""Configuration (AD-1): one TOML file plus environment variables.

Precedence, highest first: explicit keyword arguments, ``CARNEY_*`` environment variables,
a ``.env`` file in the working directory, the TOML config file, then the defaults below.
Nested keys use ``__`` in environment variables, e.g. ``CARNEY_SEC__USER_AGENT``.

The config file is ``$CARNEY_CONFIG`` if set, otherwise ``./carney.toml`` when it exists.
Secrets (NF-S2) are typed as ``SecretStr`` so they never appear in reprs, logs or the API.
"""

from __future__ import annotations

import ipaddress
import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

#: Absolute ceiling on SEC requests per second (NF-C1). The SEC limit is 10/s.
SEC_HARD_CAP_RPS = 9.0

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net"}


class ConfigError(RuntimeError):
    """Raised when the configuration cannot support the requested operation."""


class GeneralSettings(BaseModel):
    start_date: date = date(2020, 1, 1)
    data_dir: Path = Path("./data")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"


class DatabaseSettings(BaseModel):
    url: str = "postgresql+psycopg://carney:carney@localhost:5432/carney"
    pool_size: int = Field(default=5, ge=1, le=50)


class SecSettings(BaseModel):
    user_agent: str = ""
    rate_limit: float = Field(default=6.0, description="Requests per second across all processes")

    @field_validator("rate_limit")
    @classmethod
    def _cap_rate(cls, v: float) -> float:
        if not 0 < v <= SEC_HARD_CAP_RPS:
            raise ValueError(
                f"sec.rate_limit must be > 0 and <= {SEC_HARD_CAP_RPS} requests/second"
            )
        return v

    def user_agent_problem(self) -> str | None:
        """Why the configured User-Agent is unusable for SEC access (ING-4), or None if fine."""
        ua = self.user_agent.strip()
        if not ua:
            return "sec.user_agent is not set"
        match = _EMAIL_RE.search(ua)
        if not match:
            return "sec.user_agent must contain a contact email address"
        domain = match.group(0).rsplit("@", 1)[1].lower()
        if domain in _PLACEHOLDER_DOMAINS:
            return "sec.user_agent still uses the example email; put your own contact address in it"
        return None

    def require_user_agent(self) -> str:
        problem = self.user_agent_problem()
        if problem:
            raise ConfigError(
                f"{problem}. The SEC requires a User-Agent naming you and an email address, "
                'e.g. user_agent = "Jane Doe jane@example.net" (see carney.example.toml).'
            )
        return self.user_agent.strip()


def _is_loopback(address: str) -> bool:
    if address in {"localhost", ""}:
        return True
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


class ServerSettings(BaseModel):
    #: Address the HTTP server listens on.
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    #: Address the UI is reachable on from outside, when it differs from ``host``: inside Docker
    #: the server listens on 0.0.0.0 but the port is only published on the host's loopback.
    published_address: str | None = None
    #: scrypt hash produced by ``carney auth hash-password``; required when exposed (NF-S1).
    password_hash: SecretStr | None = None
    #: Directory containing the built web UI. Defaults to ``<repo>/web/build``.
    static_dir: Path | None = None

    @property
    def is_exposed(self) -> bool:
        """True when the UI is reachable from other machines (NF-S1)."""
        return not _is_loopback(self.published_address or self.host)


class ScheduleSettings(BaseModel):
    """Cron expressions (ING-1), interpreted in ``timezone``."""

    timezone: str = "America/New_York"
    sec_hourly: str = "5 * * * 1-5"
    sec_nightly: str = "30 6 * * *"
    congress_daily: str = "0 7 * * *"
    prices_nightly: str = "30 18 * * 1-5"

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {v!r}") from exc
        return v


#: Price providers carney can use (PX-2). Stooq is not one: since 2026 its downloads need a key
#: obtained through a captcha, and every page runs a browser check that scripts may not bypass.
PRICE_PROVIDERS = ("yahoo", "tiingo")


class PriceSettings(BaseModel):
    #: Tried in order for each security; tiingo is skipped without an API key.
    providers: list[str] = Field(default_factory=lambda: ["yahoo", "tiingo"])
    benchmarks: list[str] = Field(default_factory=lambda: ["SPY", "IWM", "QQQ"])
    #: Absolute daily close-to-close change above which a bar is flagged as suspicious (PX-3).
    jump_threshold: float = Field(default=0.5, gt=0)
    tiingo_api_key: SecretStr | None = None
    #: Request budgets. Yahoo publishes no limit and answers bursts with 429; Tiingo's free tier
    #: allows 50 requests an hour.
    yahoo_requests_per_hour: int = Field(default=1800, ge=1, le=7200)
    tiingo_requests_per_hour: int = Field(default=50, ge=1)

    @field_validator("providers")
    @classmethod
    def _known_providers(cls, v: list[str]) -> list[str]:
        names = [name.strip().lower() for name in v]
        unknown = [name for name in names if name not in PRICE_PROVIDERS]
        if unknown:
            hint = (
                " (Stooq now blocks scripted downloads, so carney cannot use it)"
                if "stooq" in unknown
                else ""
            )
            raise ValueError(
                f"unknown price provider(s) {', '.join(unknown)}{hint}; "
                f"choose from {', '.join(PRICE_PROVIDERS)}"
            )
        if not names:
            raise ValueError("at least one price provider is needed")
        return list(dict.fromkeys(names))

    @field_validator("benchmarks")
    @classmethod
    def _benchmark_symbols(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(symbol.strip().upper().replace(".", "-") for symbol in v))


class Form13FSettings(BaseModel):
    """Institutional holdings from Form 13F (13F-1 to 13F-6)."""

    #: Ingest 13F filings on the schedule and on first start. Explicit commands work either way.
    enabled: bool = True
    #: First start loads 13F filings filed in this many months before today: 6 covers the last
    #: two filing deadlines (45 days after each quarter end), so the last two quarters.
    bootstrap_months: int = Field(default=6, ge=1, le=60)


class Schedule13Settings(BaseModel):
    """5% holders from Schedules 13D and 13G (13D-1 to 13D-3)."""

    #: Ingest 13D and 13G filings on the schedule and on first start. Explicit commands work
    #: either way. The full history from ``general.start_date`` is a separate backfill (about
    #: 25,000 filings a year, so hours of fetching): run it from the status page or the CLI.
    enabled: bool = True
    #: First start loads the filings of this many days before today.
    bootstrap_days: int = Field(default=90, ge=1, le=730)


class Form144Settings(BaseModel):
    """Form 144 notices of proposed sales (144-1, 144-2)."""

    #: Ingest Form 144 notices on the schedule and on first start. Explicit commands work either
    #: way. History (electronic since April 2023) is a separate backfill: about 30,000 notices a
    #: year, so hours of fetching.
    enabled: bool = True
    #: First start loads the notices of this many days before today.
    bootstrap_days: int = Field(default=90, ge=1, le=730)


#: Ceiling on requests per second to each Congress site (House Clerk, Senate eFD).
CONGRESS_HARD_CAP_RPS = 2.0


class CongressSettings(BaseModel):
    """Members of Congress and their trade reports (CG-1 to CG-8)."""

    #: Ingest Congress on the schedule and on first start. Explicit commands work either way.
    enabled: bool = True
    #: Each chamber's source can be turned off on its own.
    house: bool = True
    #: Off unless turned on: the Senate's eFD asks every visitor to agree to its prohibition
    #: statement (no unlawful or commercial use, no credit ratings, no soliciting money), and
    #: turning this on agrees to it for you. From some networks the eFD refuses automated
    #: access (403); the source then stops and the status page says why (NF-C2).
    senate: bool = False
    #: Requests per second to each site (polite: the sites publish no limit).
    rate_limit: float = 1.0
    #: Member data (CG-7): the public-domain congress-legislators project.
    members_url: str = "https://unitedstates.github.io/congress-legislators"
    #: First start loads the reports of the current year and this many years before it.
    bootstrap_years: int = Field(default=0, ge=0, le=10)
    #: A trade reported more than this many days after it happened is late (CG-8, STOCK Act).
    late_days: int = Field(default=45, ge=1)

    @field_validator("rate_limit")
    @classmethod
    def _cap_rate(cls, v: float) -> float:
        if not 0 < v <= CONGRESS_HARD_CAP_RPS:
            raise ValueError(
                f"congress.rate_limit must be > 0 and <= {CONGRESS_HARD_CAP_RPS} requests/second"
            )
        return v

    @field_validator("members_url")
    @classmethod
    def _no_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")


class OpenFigiSettings(BaseModel):
    #: Optional free key: 100 CUSIPs a request and a 10x faster rate.
    api_key: SecretStr | None = None
    #: Each mapping run stops after this long and continues on the next run (SRS Q-3).
    max_minutes_per_run: int = Field(60, ge=1, le=24 * 60)


class ClusterSettings(BaseModel):
    """Insider clusters (AN-1): issuers where several insiders bought within a window, or the CEO
    or CFO bought a lot. Defaults for the screener; backtests take their own parameters."""

    #: Distinct insiders buying in the window ...
    min_insiders: int = Field(default=3, ge=1, le=50)
    #: ... for at least this many dollars together ...
    min_value: float = Field(default=250_000, ge=0)
    #: ... within this many days, by public date.
    window_days: int = Field(default=30, ge=1, le=365)
    #: Or one CEO or CFO buying at least this much in the window (0 turns the rule off).
    ceo_cfo_value: float = Field(default=100_000, ge=0)
    #: Count trades under a Rule 10b5-1 plan (excluded by default).
    include_planned: bool = False
    #: Count owners who are only 10% holders, not officers or directors (excluded by default).
    include_ten_percent: bool = False


class AnalyticsSettings(BaseModel):
    clusters: ClusterSettings = Field(default_factory=ClusterSettings)


class BacktestSettings(BaseModel):
    """Backtests (§3.5)."""

    #: Python modules with your own strategies (BT-11), imported when backtests run: each
    #: registers its strategies with ``carney.backtest.interface.register``.
    strategy_modules: list[str] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CARNEY_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    general: GeneralSettings = Field(default_factory=GeneralSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    sec: SecSettings = Field(default_factory=SecSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    schedules: ScheduleSettings = Field(default_factory=ScheduleSettings)
    prices: PriceSettings = Field(default_factory=PriceSettings)
    form13f: Form13FSettings = Field(default_factory=Form13FSettings)
    schedule13: Schedule13Settings = Field(default_factory=Schedule13Settings)
    form144: Form144Settings = Field(default_factory=Form144Settings)
    congress: CongressSettings = Field(default_factory=CongressSettings)
    openfigi: OpenFigiSettings = Field(default_factory=OpenFigiSettings)
    backtest: BacktestSettings = Field(default_factory=BacktestSettings)
    analytics: AnalyticsSettings = Field(default_factory=AnalyticsSettings)

    @model_validator(mode="after")
    def _exposed_needs_password(self) -> Settings:
        if self.server.is_exposed and not self.server.password_hash:
            raise ValueError(
                "the UI is exposed beyond localhost, so server.password_hash must be set (NF-S1). "
                "Create one with `carney auth hash-password`."
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings, dotenv_settings]
        config_file = config_path()
        if config_file is not None:
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=config_file))
        return tuple(sources)

    @property
    def raw_dir(self) -> Path:
        return self.general.data_dir / "raw"


def config_path() -> Path | None:
    """The TOML config file in effect, if any."""
    explicit = os.environ.get("CARNEY_CONFIG")
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ConfigError(f"CARNEY_CONFIG points to {path}, which does not exist")
        return path
    default = Path("carney.toml")
    return default if default.is_file() else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, loaded once."""
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
