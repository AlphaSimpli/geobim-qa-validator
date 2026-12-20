"""Initial schema: clash set configs, audit runs and issues.

Revision ID: 20261220_0001
Revises:
Create Date: 2026-12-20 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261220_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "clash_set_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("selector_a", sa.String(length=1024), nullable=False),
        sa.Column("selector_b", sa.String(length=1024), nullable=False),
        sa.Column("source_mode_a", sa.String(length=32), nullable=False),
        sa.Column("source_mode_b", sa.String(length=32), nullable=False),
        sa.Column("tolerance", sa.Float(), nullable=True),
        sa.Column("clearance", sa.Float(), nullable=True),
        sa.Column("allow_touching", sa.Boolean(), nullable=False),
        sa.Column("check_all", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "audit_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("ifc_object_key", sa.String(length=512), nullable=False),
        sa.Column("ids_object_key", sa.String(length=512), nullable=True),
        sa.Column("ids_source", sa.String(length=32), nullable=False),
        sa.Column("ids_filename", sa.String(length=255), nullable=True),
        sa.Column("glb_object_key", sa.String(length=512), nullable=True),
        sa.Column("report_object_key", sa.String(length=512), nullable=True),
        sa.Column("clash_set_ids", sa.JSON(), nullable=False),
        sa.Column("clash_set_names", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("total_elements", sa.Integer(), nullable=False),
        sa.Column("total_checks", sa.Integer(), nullable=False),
        sa.Column("passed_checks", sa.Integer(), nullable=False),
        sa.Column("failed_checks", sa.Integer(), nullable=False),
        sa.Column("accuracy_pct", sa.Float(), nullable=True),
        sa.Column("specs_total", sa.Integer(), nullable=False),
        sa.Column("specs_passed", sa.Integer(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_runs_created_at", "audit_runs", ["created_at"], unique=False)
    op.create_index("ix_audit_runs_status", "audit_runs", ["status"], unique=False)

    op.create_table(
        "issues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("audit_run_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("fingerprint", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=320), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("severity", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("ifc_global_id", sa.String(length=64), nullable=True),
        sa.Column("ifc_class", sa.String(length=64), nullable=True),
        sa.Column("element_name", sa.String(length=255), nullable=True),
        sa.Column("related_global_id", sa.String(length=64), nullable=True),
        sa.Column("related_ifc_class", sa.String(length=64), nullable=True),
        sa.Column("related_element_name", sa.String(length=255), nullable=True),
        sa.Column("specification", sa.String(length=255), nullable=True),
        sa.Column("requirement", sa.String(length=255), nullable=True),
        sa.Column("location", sa.JSON(), nullable=True),
        sa.Column("location_2", sa.JSON(), nullable=True),
        sa.Column("distance", sa.Float(), nullable=True),
        sa.Column("clash_mode", sa.String(length=32), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("assignee", sa.String(length=255), nullable=True),
        sa.Column("review_history", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("severity >= 1 AND severity <= 5", name="ck_issues_severity_range"),
        sa.ForeignKeyConstraint(["audit_run_id"], ["audit_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("audit_run_id", "fingerprint", name="uq_issues_audit_fingerprint"),
    )
    op.create_index("ix_issues_audit_run_id", "issues", ["audit_run_id"], unique=False)
    op.create_index("ix_issues_status", "issues", ["status"], unique=False)
    op.create_index("ix_issues_ifc_global_id", "issues", ["ifc_global_id"], unique=False)
    op.create_index("ix_issues_audit_severity", "issues", ["audit_run_id", "severity"], unique=False)
    op.create_index("ix_issues_audit_status", "issues", ["audit_run_id", "status"], unique=False)
    op.create_index("ix_issues_audit_source", "issues", ["audit_run_id", "source_type"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_issues_audit_source", table_name="issues")
    op.drop_index("ix_issues_audit_status", table_name="issues")
    op.drop_index("ix_issues_audit_severity", table_name="issues")
    op.drop_index("ix_issues_ifc_global_id", table_name="issues")
    op.drop_index("ix_issues_status", table_name="issues")
    op.drop_index("ix_issues_audit_run_id", table_name="issues")
    op.drop_table("issues")
    op.drop_index("ix_audit_runs_status", table_name="audit_runs")
    op.drop_index("ix_audit_runs_created_at", table_name="audit_runs")
    op.drop_table("audit_runs")
    op.drop_table("clash_set_configs")
