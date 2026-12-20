"""FastAPI application entrypoint with startup model loading, CORS, and SPA serving."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.routes import router as api_router
from backend.app.core.config import BASE_DIR, settings
from backend.app.core.logging_config import logger
from backend.app.db.database import init_db
from backend.app.services.model_registry import model_registry


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize SQLite schema and load trained ML pipelines once on startup."""
    init_db()
    if not model_registry.loaded:
        model_registry.load()
    logger.info("JobShield AI backend startup complete (public_isolation=%s).", settings.PUBLIC_ISOLATION_MODE)
    yield
    logger.info("JobShield AI backend shutdown.")


def _resolve_frontend_dist() -> Path | None:
    candidates = []
    if settings.FRONTEND_DIST_DIR is not None:
        candidates.append(settings.FRONTEND_DIST_DIR)
    candidates.append(BASE_DIR / "frontend_dist")
    candidates.append(BASE_DIR / "frontend" / "dist")
    for path in candidates:
        if path.exists() and (path / "index.html").is_file():
            # Only auto-serve frontend/dist when explicitly requested or running container layout
            if path == BASE_DIR / "frontend" / "dist" and settings.FRONTEND_DIST_DIR is None:
                continue
            return path.resolve()
    return None


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description="Explainable Machine Learning Fake Job Posting Detection API",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_origin_regex=settings.CORS_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_error path=%s err_type=%s", request.url.path, type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error while processing request."},
        )

    app.include_router(api_router)

    dist_dir = _resolve_frontend_dist()
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="spa-assets")

        index_html = dist_dir / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str):
            # Never hijack /api/* paths with index.html
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found.")

            if full_path:
                target = (dist_dir / full_path).resolve()
                try:
                    target.relative_to(dist_dir)
                except ValueError:
                    raise HTTPException(status_code=404, detail="Not found.")
                if target.is_file():
                    return FileResponse(target)

            return FileResponse(index_html)

    return app


app = create_app()
