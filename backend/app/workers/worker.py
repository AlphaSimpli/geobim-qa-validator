"""RQ worker entrypoint: ``python -m app.workers.worker``."""

from __future__ import annotations

import time

from rq import Worker

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.storage import ensure_storage_ready
from app.workers.queue import get_queue, redis_connection

logger = get_logger(__name__)


def _wait_for_redis(connection, attempts: int = 30, delay: float = 1.0) -> None:
    for attempt in range(1, attempts + 1):
        try:
            connection.ping()
            return
        except Exception as exc:
            if attempt == attempts:
                raise
            logger.info("Waiting for Redis (%d/%d): %s", attempt, attempts, exc)
            time.sleep(delay)


def _wait_for_storage(attempts: int = 10, delay: float = 1.0) -> None:
    for attempt in range(1, attempts + 1):
        try:
            ensure_storage_ready()
            return
        except Exception as exc:
            if attempt == attempts:
                logger.warning("Object storage not ready at worker start: %s", exc)
                return
            logger.info("Waiting for object storage (%d/%d): %s", attempt, attempts, exc)
            time.sleep(delay)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    connection = redis_connection()
    _wait_for_redis(connection)
    _wait_for_storage()
    queue = get_queue(connection)
    worker = Worker([queue], connection=connection, default_result_ttl=3600)
    logger.info(
        "RQ worker listening on queue '%s' (mode=%s, storage=%s)",
        settings.rq_queue_name,
        settings.task_mode,
        settings.storage_backend,
    )
    worker.work(with_scheduler=False)


if __name__ == "__main__":
    main()
