"""FastAPI application factory for GeoBIM QA Validator."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import configure_logging, get_logger
from app.core.storage import ensure_storage_ready
from app.services.clash_defaults import seed_default_clash_sets

logger = get_logger(__name__)


def _bootstrap_storage() -> None:
    try:
        ensure_storage_ready()
        logger.info("Object storage ready (backend=%s)", get_settings().storage_backend)
    except Exception as exc:
        logger.warning("Object storage not ready at startup (will retry lazily): %s", exc)


def _bootstrap_database() -> None:
    try:
        with session_scope() as db:
            inserted = seed_default_clash_sets(db)
        if inserted:
            logger.info("Seeded %d default clash sets", inserted)
    except Exception as exc:
        logger.warning("Could not seed default clash sets at startup: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("Starting %s v%s (%s)", settings.app_name, settings.app_version, settings.environment)
    _bootstrap_storage()
    _bootstrap_database()
    yield
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Automated BIM quality assurance: IDS metadata validation, 3D clash and "
            "clearance detection, review workflow tracking and BCF 3.0 export."
        ),
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition", "Content-Length"],
    )
    app.include_router(api_router, prefix=settings.api_prefix)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "version": settings.app_version,
            "docs": "/docs",
            "health": f"{settings.api_prefix}/health",
        }

    return app


app = create_app()
