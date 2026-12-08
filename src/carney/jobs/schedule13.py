"""Schedule 13D and 13G ingestion jobs (``carney.sec.schedule13_*``): see ``sec_forms``."""

from __future__ import annotations

from carney.jobs.sec_forms import register
from carney.sources.sec.schedule13 import ingest

JOBS = register("schedule13", ingest, "Schedules 13D/G", lambda s: s.schedule13.enabled)
