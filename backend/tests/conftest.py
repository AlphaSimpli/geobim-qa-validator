"""Pytest fixtures: isolated SQLite DB, local object storage and TestClient.

Environment variables are set *before* any application module is imported so
the SQLAlchemy engine, settings cache and storage singleton all bind to the
throw-away test database / directory.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="geobim-tests-"))
REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLES_DIR = REPO_ROOT / "samples"

os.environ["DATABASE_URL"] = f"sqlite:///{_TMP_ROOT / 'test.db'}"
os.environ["TASK_MODE"] = "inline"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["LOCAL_STORAGE_DIR"] = str(_TMP_ROOT / "storage")
os.environ["ENVIRONMENT"] = "test"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["SAMPLES_DIR"] = str(SAMPLES_DIR)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete  # noqa: E402

from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.audit import AuditModel, AuditRun, ClashSetConfig, Issue  # noqa: E402
from app.services.clash_defaults import seed_default_clash_sets  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema() -> Iterator[None]:
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


@pytest.fixture(scope="session")
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _clean_state(client: TestClient) -> Iterator[None]:
    """Reset tables and object storage before every test for isolation."""

    with SessionLocal() as db:
        db.execute(delete(Issue))
        db.execute(delete(AuditModel))
        db.execute(delete(AuditRun))
        db.execute(delete(ClashSetConfig))
        db.commit()
        seed_default_clash_sets(db)
    storage_dir = Path(os.environ["LOCAL_STORAGE_DIR"])
    shutil.rmtree(storage_dir, ignore_errors=True)
    storage_dir.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture(scope="session")
def samples_dir() -> Path:
    return SAMPLES_DIR


def run_demo(client: TestClient) -> dict:
    response = client.post("/api/v1/audits/demo")
    assert response.status_code == 201, response.text
    return response.json()
