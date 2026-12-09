"""The FastAPI application: JSON API under ``/api`` plus the built web UI (AD-5)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import Engine

from carney import __version__
from carney.api import auth
from carney.api.routers import (
    analytics,
    backtests,
    congress,
    cusips,
    entities,
    form144,
    funds,
    health,
    holders,
    insider,
    members,
    prices,
    returns,
    screeners,
    status,
)
from carney.config import Settings, get_settings
from carney.db.engine import make_engine, session_factory

_REPO_STATIC_DIR = Path(__file__).resolve().parents[3] / "web" / "build"


def create_app(settings: Settings | None = None, *, engine: Engine | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = engine or make_engine(settings.database.url, pool_size=settings.database.pool_size)

    app = FastAPI(
        title="carney",
        version=__version__,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory(engine)
    app.add_middleware(auth.AuthMiddleware, settings=settings)

    app.include_router(health.router, prefix="/api")
    app.include_router(auth.build_router(settings), prefix="/api")
    app.include_router(insider.router, prefix="/api")
    app.include_router(entities.router, prefix="/api")
    app.include_router(funds.router, prefix="/api")
    app.include_router(screeners.router, prefix="/api")
    app.include_router(status.router, prefix="/api")
    app.include_router(cusips.router, prefix="/api")
    app.include_router(congress.router, prefix="/api")
    app.include_router(members.router, prefix="/api")
    app.include_router(holders.router, prefix="/api")
    app.include_router(form144.router, prefix="/api")
    app.include_router(prices.router, prefix="/api")
    app.include_router(returns.router, prefix="/api")
    app.include_router(backtests.router, prefix="/api")
    app.include_router(analytics.router, prefix="/api")

    @app.get("/api/{path:path}", include_in_schema=False)
    def api_not_found(path: str) -> None:
        raise HTTPException(status_code=404, detail="Not found")

    _mount_ui(app, settings.server.static_dir or _REPO_STATIC_DIR)
    return app


def _mount_ui(app: FastAPI, static_dir: Path) -> None:
    """Serve the SvelteKit static build, falling back to index.html for client-side routes."""
    root = static_dir.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False, response_model=None)
    def ui(path: str) -> FileResponse | HTMLResponse:
        if not index.is_file():
            return HTMLResponse(
                "<h1>carney</h1><p>The web UI has not been built. Run <code>npm run build</code> "
                "in <code>web/</code>, or use the Docker image. The API is at "
                '<a href="/api/docs">/api/docs</a>.</p>',
                status_code=503,
            )
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            immutable = path.startswith("_app/immutable/")
            cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
            return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
