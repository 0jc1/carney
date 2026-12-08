"""Everything a Congress ingestion job needs, opened once per job."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from carney.archive import RawArchive
from carney.config import Settings
from carney.net.congress import CongressClient
from carney.sources.sec.edgar import EASTERN

#: Rate limiter keys, one per site.
HOUSE_SITE = "house"
SENATE_SITE = "senate"
MEMBERS_SITE = "congress-legislators"


@dataclass
class CongressContext:
    settings: Settings
    engine: Engine
    sessions: sessionmaker[Session]
    archive: RawArchive
    house: CongressClient
    senate: CongressClient
    members: CongressClient
    #: Fixed "today" (tests); None means the real date.
    today_override: date | None = None

    def today(self) -> date:
        """Today in Washington."""
        return self.today_override or datetime.now(EASTERN).date()

    def now(self) -> datetime:
        return datetime.now(UTC)


@contextmanager
def open_congress(
    settings: Settings,
    engine: Engine,
    *,
    house: CongressClient | None = None,
    senate: CongressClient | None = None,
    members: CongressClient | None = None,
) -> Iterator[CongressContext]:
    """A context with one client per site, each sharing its database rate limiter (unless
    given)."""
    rate = settings.congress.rate_limit
    with ExitStack() as stack:

        def client(given: CongressClient | None, key: str) -> CongressClient:
            if given is not None:
                return given
            return stack.enter_context(CongressClient.for_site(engine, key, rate))

        yield CongressContext(
            settings=settings,
            engine=engine,
            sessions=sessionmaker(bind=engine, expire_on_commit=False),
            archive=RawArchive(settings.raw_dir),
            house=client(house, HOUSE_SITE),
            senate=client(senate, SENATE_SITE),
            members=client(members, MEMBERS_SITE),
        )
