"""Liveness and readiness endpoints."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.storage import get_storage
from app.schemas import DependencyHealth, HealthResponse
from app.workers.queue import redis_connection

router = APIRouter(tags=["health"])


def _timed(check) -> DependencyHealth:
    started = time.perf_counter()
    try:
        detail = check()
    except Exception as exc:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return DependencyHealth(
            status="down", detail=f"{type(exc).__name__}: {exc}"[:300], latency_ms=elapsed
        )
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    return DependencyHealth(
        status="up", detail=detail if isinstance(detail, str) else None, latency_ms=elapsed
    )


def _check_database(db: Session) -> str:
    db.execute(text("SELECT 1"))
    return "SELECT 1 ok"


def _check_redis() -> str:
    connection = redis_connection()
    try:
        if not connection.ping():
            raise RuntimeError("Redis ping returned falsy")
    finally:
        connection.close()
    return "PING ok"


def _check_storage() -> str:
    storage = get_storage()
    storage.check()
    return f"{type(storage).__name__} ready"


@router.get("/health", response_model=HealthResponse)
def health(db: Session = Depends(get_db)) -> HealthResponse:
    """Readiness probe: reports database, Redis and object storage."""

    settings = get_settings()
    checks = {
        "database": _timed(lambda: _check_database(db)),
        "redis": _timed(_check_redis),
        "storage": _timed(_check_storage),
    }
    healthy = all(check.status == "up" for check in checks.values())
    return HealthResponse(
        status="ok" if healthy else "degraded",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(UTC),
        checks=checks,
    )


@router.get("/health/live")
def liveness() -> dict[str, str]:
    settings = get_settings()
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}
