"""OM-Migration-orchestrator FastAPI application entry point."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.auth.global_auth import GlobalAuthManager
from app.auth.router import router as auth_router
from app.auth.session_store import InMemorySessionStore
from app.config import REPO_ROOT, get_settings
from app.healthz import router as healthz_router
from app.logging_config import configure_logging
from app.tools.assessment.router import router as assessment_router
from app.tools.database.router import router as database_router
from app.tools.vm_migration.router import router as vm_migration_router

log = logging.getLogger(__name__)


def _frontend_dist_dir() -> Path:
    return REPO_ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    store = InMemorySessionStore(ttl_seconds=settings.session_ttl_seconds)
    app.state.auth_manager = GlobalAuthManager(settings=settings, store=store)
    log.info("OM-Migration-orchestrator started on %s:%s", settings.app_host, settings.app_port)
    yield
    log.info("OM-Migration-orchestrator shutting down.")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="OM-Migration-orchestrator", version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(healthz_router)
    app.include_router(auth_router)
    app.include_router(vm_migration_router)
    app.include_router(assessment_router)
    app.include_router(database_router)

    _mount_spa(app)
    return app


def _mount_spa(app: FastAPI) -> None:
    """Serve the built React SPA when present (production mode).

    In dev, the SPA is served by Vite on a separate port; this mount is a no-op
    because frontend/dist does not exist until `npm run build`.
    """
    dist_dir = _frontend_dist_dir()
    if not dist_dir.exists():
        log.info("Frontend build not found at %s. API-only mode.", dist_dir)
        return

    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str, request: Request):
        # API and health requests must never be intercepted by the SPA.
        if full_path.startswith(("api/", "healthz", "assets/")):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = dist_dir / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(dist_dir / "index.html")


app = create_app()
