from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from carney import __version__
from carney.api.deps import DbSession

router = APIRouter(tags=["system"])


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    database: bool


@router.get("/health", response_model=Health)
def health(db: DbSession) -> Health:
    """Liveness check; reachable without signing in."""
    try:
        db.execute(text("SELECT 1"))
        database_ok = True
    except SQLAlchemyError:
        database_ok = False
    return Health(
        status="ok" if database_ok else "degraded", version=__version__, database=database_ok
    )
