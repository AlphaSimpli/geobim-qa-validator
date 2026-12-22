"""Infrastructure tests: Alembic migrations, queue helper and optional PostgreSQL."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config

import app.workers.queue as queue_module
from alembic import command
from app.workers.queue import QueueUnavailableError, enqueue_audit

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _alembic_config() -> Config:
    return Config(str(BACKEND_DIR / "alembic.ini"))


def _table_names(database_url: str) -> set[str]:
    assert database_url.startswith("sqlite:///")
    path = database_url.removeprefix("sqlite:///")
    with sqlite3.connect(path) as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _columns(db_path: Path, table: str) -> set[str]:
    with sqlite3.connect(db_path) as connection:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}


AUDIT_MODEL_COLUMNS = {
    "id",
    "audit_id",
    "filename",
    "discipline",
    "ifc_schema",
    "length_unit",
    "element_count",
    "s3_key_ifc",
    "s3_key_glb",
    "ids_s3_key",
    "ids_filename",
    "ids_summary",
    "accuracy_pct",
    "glb_node_count",
    "glb_size_bytes",
    "bounds_local",
    "bounds_global",
    "geolocation",
    "created_at",
}
GEOREF_AUDIT_COLUMNS = {"georef_status", "georef_report", "expected_epsg"}
PROVENANCE_ISSUE_COLUMNS = {
    "model_a_id",
    "model_b_id",
    "model_a_discipline",
    "model_b_discipline",
    "model_a_name",
    "model_b_name",
}


def test_alembic_upgrade_and_downgrade_on_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "migrate.db"
        url = f"sqlite:///{db_path}"
        monkeypatch.setenv("DATABASE_URL", url)
        cfg = _alembic_config()

        command.upgrade(cfg, "head")
        tables = _table_names(url)
        assert {"clash_set_configs", "audit_runs", "issues", "audit_models", "alembic_version"} <= tables

        # Column-level sanity check for the issues table.
        with sqlite3.connect(db_path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(issues)").fetchall()}
            # (seq, name, unique, origin, partial)
            index_rows = connection.execute("PRAGMA index_list(issues)").fetchall()
        assert {"audit_run_id", "fingerprint", "severity", "status", "review_history", "details"} <= columns
        assert columns >= PROVENANCE_ISSUE_COLUMNS
        index_names = {row[1] for row in index_rows}
        assert "ix_issues_audit_severity" in index_names
        # The (audit_run_id, fingerprint) UniqueConstraint is enforced by a unique index.
        assert any(row[2] == 1 for row in index_rows)

        command.downgrade(cfg, "base")
        remaining = _table_names(url)
        assert not ({"clash_set_configs", "audit_runs", "issues", "audit_models"} & remaining)

        command.upgrade(cfg, "head")
        assert {"clash_set_configs", "audit_runs", "issues", "audit_models"} <= _table_names(url)


def test_migration_0002_federated_schema_is_reversible(monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "federated_migrate.db"
        url = f"sqlite:///{db_path}"
        monkeypatch.setenv("DATABASE_URL", url)
        cfg = _alembic_config()

        command.upgrade(cfg, "head")
        assert "audit_models" in _table_names(url)
        assert _columns(db_path, "audit_models") == AUDIT_MODEL_COLUMNS
        assert _columns(db_path, "audit_runs") >= GEOREF_AUDIT_COLUMNS
        assert _columns(db_path, "issues") >= PROVENANCE_ISSUE_COLUMNS

        with sqlite3.connect(db_path) as connection:
            model_indexes = {
                row[1]: row for row in connection.execute("PRAGMA index_list(audit_models)").fetchall()
            }
            assert "ix_audit_models_audit_id" in model_indexes
            assert model_indexes["ix_audit_models_audit_id"][2] == 0  # non-unique index

            # The discipline CHECK constraint accepts known values and rejects others.
            insert_sql = (
                "INSERT INTO audit_models (id, audit_id, filename, discipline, ifc_schema, "
                "length_unit, element_count, s3_key_ifc, glb_node_count, glb_size_bytes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            )
            connection.execute(
                insert_sql,
                ("a" * 32, "b" * 32, "arch.ifc", "ARCH", "IFC4", "METRE", 4, "k", 4, 10, "2026-12-21"),
            )
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    insert_sql,
                    ("c" * 32, "b" * 32, "bad.ifc", "INVALID", "IFC4", "METRE", 1, "k", 1, 10, "2026-12-21"),
                )

        # Downgrading one revision removes only the federated additions.
        command.downgrade(cfg, "20261220_0001")
        assert "audit_models" not in _table_names(url)
        assert not (GEOREF_AUDIT_COLUMNS & _columns(db_path, "audit_runs"))
        assert not (PROVENANCE_ISSUE_COLUMNS & _columns(db_path, "issues"))
        assert {"total_checks", "accuracy_pct", "summary"} <= _columns(db_path, "audit_runs")
        assert {"fingerprint", "details", "review_history"} <= _columns(db_path, "issues")

        # Re-upgrading restores the full schema.
        command.upgrade(cfg, "head")
        assert "audit_models" in _table_names(url)
        assert _columns(db_path, "audit_runs") >= GEOREF_AUDIT_COLUMNS
        assert _columns(db_path, "issues") >= PROVENANCE_ISSUE_COLUMNS


def test_alembic_check_reports_no_drift() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "drift.db"
        url = f"sqlite:///{db_path}"
        previous = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = url
        try:
            cfg = _alembic_config()
            command.upgrade(cfg, "head")
            command.check(cfg)  # raises AutogenerateDiffsDetected on schema drift
        finally:
            if previous is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous


class _FakeQueue:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[tuple, dict]] = []
        self.error = error

    def enqueue(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(id="job-42")


def test_enqueue_audit_rq_mode_delegates_to_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeQueue()
    monkeypatch.setattr(
        queue_module,
        "get_settings",
        lambda: SimpleNamespace(task_mode="rq", clash_job_timeout_seconds=900),
    )
    monkeypatch.setattr(queue_module, "get_queue", lambda: fake)
    job_id = enqueue_audit("audit-123")
    assert job_id == "job-42"
    assert len(fake.calls) == 1
    args, kwargs = fake.calls[0]
    assert args == ("app.services.pipeline.run_audit", "audit-123")
    assert kwargs["raise_on_error"] is True
    assert kwargs["job_timeout"] == 900
    assert kwargs["result_ttl"] == 3600 and kwargs["failure_ttl"] == 86400


def test_enqueue_audit_wraps_queue_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeQueue(error=ConnectionError("redis unreachable"))
    monkeypatch.setattr(
        queue_module, "get_settings", lambda: SimpleNamespace(task_mode="rq", clash_job_timeout_seconds=60)
    )
    monkeypatch.setattr(queue_module, "get_queue", lambda: fake)
    with pytest.raises(QueueUnavailableError):
        enqueue_audit("audit-999")


def test_enqueue_audit_inline_mode_runs_synchronously(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(queue_module, "get_settings", lambda: SimpleNamespace(task_mode="inline"))
    monkeypatch.setattr(queue_module, "run_audit", lambda audit_id: calls.append(audit_id) or "succeeded")
    assert enqueue_audit("audit-inline") == "inline"
    assert calls == ["audit-inline"]


@pytest.mark.postgres
def test_postgres_migration_and_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    pg_url = os.environ.get("TEST_DATABASE_URL")
    if not pg_url:
        pytest.skip("TEST_DATABASE_URL not set")
    from sqlalchemy import create_engine, delete, func, select
    from sqlalchemy.orm import Session

    from app.core.db import Base
    from app.models.audit import AuditRun, ClashSetConfig, Issue, utcnow
    from app.services.clash_defaults import seed_default_clash_sets

    monkeypatch.setenv("DATABASE_URL", pg_url)
    cfg = _alembic_config()
    command.upgrade(cfg, "head")
    command.check(cfg)

    pg_engine = create_engine(pg_url, future=True)
    try:
        with Session(pg_engine) as session:
            # Clean slate then seed defaults.
            session.execute(delete(Issue))
            session.execute(delete(AuditRun))
            session.execute(delete(ClashSetConfig))
            session.commit()
            assert seed_default_clash_sets(session) == 3
            assert seed_default_clash_sets(session) == 0
            count = session.scalar(select(func.count()).select_from(ClashSetConfig))
            assert count == 3

            audit = AuditRun(
                name="Postgres smoke",
                original_filename="smoke.ifc",
                ifc_object_key="audits/x/source.ifc",
                clash_set_ids=[],
                clash_set_names=[],
                summary={},
            )
            session.add(audit)
            session.flush()
            session.add(
                Issue(
                    audit_run_id=audit.id,
                    source_type="ids",
                    fingerprint="pg-smoke",
                    title="Postgres issue",
                    description="Round-trip JSON + UUID",
                    severity=4,
                    details={"clash_sets": []},
                    review_history=[],
                    location={"x": 1.0, "y": 2.0, "z": 3.0},
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
            session.commit()
            loaded = session.get(AuditRun, audit.id)
            assert loaded is not None and len(loaded.issues) == 1
            assert loaded.issues[0].location == {"x": 1.0, "y": 2.0, "z": 3.0}
            session.execute(delete(Issue))
            session.execute(delete(AuditRun))
            session.commit()
    finally:
        pg_engine.dispose()
        assert Base.metadata is not None
