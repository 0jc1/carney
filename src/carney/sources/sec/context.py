"""Everything an SEC ingestion job needs, opened once per job."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from carney.archive import RawArchive
from carney.config import Settings
from carney.net.openfigi import OpenFigiClient
from carney.net.sec import SecClient
from carney.sources.sec.edgar import EASTERN


@dataclass
class SecContext:
    settings: Settings
    engine: Engine
    sessions: sessionmaker[Session]
    client: SecClient
    archive: RawArchive
    #: Fixed "today" (tests); None means the real date.
    today_override: date | None = None
    #: OpenFIGI client for CUSIP mapping (tests); None opens one from the settings.
    figi: OpenFigiClient | None = None

    @property
    def tmp_dir(self) -> Path:
        """Scratch space for downloads; files are moved into the archive when complete."""
        return self.settings.general.data_dir / "tmp"

    def today(self) -> date:
        """Today on EDGAR's calendar (US Eastern)."""
        return self.today_override or datetime.now(EASTERN).date()


@contextmanager
def open_sec(
    settings: Settings, engine: Engine, *, client: SecClient | None = None
) -> Iterator[SecContext]:
    """A context with an SEC client sharing the database rate limiter (unless one is given)."""
    own_client = client is None
    sec = client or SecClient.from_settings(settings, engine)
    try:
        yield SecContext(
            settings=settings,
            engine=engine,
            sessions=sessionmaker(bind=engine, expire_on_commit=False),
            client=sec,
            archive=RawArchive(settings.general.data_dir / "raw"),
        )
    finally:
        if own_client:
            sec.close()
