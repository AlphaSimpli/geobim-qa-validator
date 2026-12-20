"""Queue abstraction for audit jobs (RQ in containers, inline in tests)."""

from __future__ import annotations

import redis
from rq import Queue

from app.core.config import get_settings
from app.core.logging import get_logger
from app.services.pipeline import run_audit

logger = get_logger(__name__)


class QueueUnavailableError(RuntimeError):
    """Raised when the Redis/RQ backend cannot accept a job."""


def redis_connection() -> redis.Redis:
    settings = get_settings()
    return redis.Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=3,
        socket_timeout=5,
        health_check_interval=30,
    )


def get_queue(connection: redis.Redis | None = None) -> Queue:
    settings = get_settings()
    return Queue(settings.rq_queue_name, connection=connection or redis_connection())


def enqueue_audit(audit_id: str) -> str:
    """Schedule an audit run; executes synchronously when ``TASK_MODE=inline``."""

    settings = get_settings()
    if settings.task_mode == "inline":
        run_audit(audit_id)
        return "inline"
    try:
        queue = get_queue()
        job = queue.enqueue(
            "app.services.pipeline.run_audit",
            audit_id,
            raise_on_error=True,
            job_timeout=settings.clash_job_timeout_seconds,
            result_ttl=3600,
            failure_ttl=86400,
        )
    except Exception as exc:
        raise QueueUnavailableError(f"Could not enqueue audit job: {exc}") from exc
    job_id = str(job.id or "")
    logger.info("Enqueued audit %s as RQ job %s", audit_id, job_id)
    return job_id


__all__ = ["QueueUnavailableError", "enqueue_audit", "get_queue", "redis_connection"]
