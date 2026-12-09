"""Form 144 ingestion jobs (``carney.sec.form144_*``): see ``sec_forms``."""

from __future__ import annotations

from carney.jobs.sec_forms import register
from carney.sources.sec.form144 import ingest

JOBS = register("form144", ingest, "Form 144", lambda s: s.form144.enabled)
