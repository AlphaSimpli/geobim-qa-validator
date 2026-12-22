"""Federated models, georeferencing results and model provenance on issues.

Revision ID: 20261221_0002
Revises: 20261220_0001
Create Date: 2026-12-21 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261221_0002"
down_revision: str | None = "20261220_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_models",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("audit_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("discipline", sa.String(length=32), nullable=False),
        sa.Column("ifc_schema", sa.String(length=32), nullable=False),
        sa.Column("length_unit", sa.String(length=32), nullable=False),
        sa.Column("element_count", sa.Integer(), nullable=False),
        sa.Column("s3_key_ifc", sa.String(length=512), nullable=False),
        sa.Column("s3_key_glb", sa.String(length=512), nullable=True),
        sa.Column("ids_s3_key", sa.String(length=512), nullable=True),
        sa.Column("ids_filename", sa.String(length=255), nullable=True),
        sa.Column("ids_summary", sa.JSON(), nullable=True),
        sa.Column("accuracy_pct", sa.Float(), nullable=True),
        sa.Column("glb_node_count", sa.Integer(), nullable=False),
        sa.Column("glb_size_bytes", sa.Integer(), nullable=False),
        sa.Column("bounds_local", sa.JSON(), nullable=True),
        sa.Column("bounds_global", sa.JSON(), nullable=True),
        sa.Column("geolocation", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "discipline IN ('ARCH', 'STR', 'MEP', 'SITE', 'OTHER')",
            name="ck_audit_models_discipline",
        ),
        sa.ForeignKeyConstraint(["audit_id"], ["audit_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_models_audit_id", "audit_models", ["audit_id"], unique=False)

    with op.batch_alter_table("audit_runs") as batch_op:
        batch_op.add_column(sa.Column("georef_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("georef_report", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("expected_epsg", sa.String(length=64), nullable=True))

    with op.batch_alter_table("issues") as batch_op:
        batch_op.add_column(sa.Column("model_a_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("model_b_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("model_a_discipline", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("model_b_discipline", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("model_a_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("model_b_name", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("issues") as batch_op:
        batch_op.drop_column("model_b_name")
        batch_op.drop_column("model_a_name")
        batch_op.drop_column("model_b_discipline")
        batch_op.drop_column("model_a_discipline")
        batch_op.drop_column("model_b_id")
        batch_op.drop_column("model_a_id")

    with op.batch_alter_table("audit_runs") as batch_op:
        batch_op.drop_column("expected_epsg")
        batch_op.drop_column("georef_report")
        batch_op.drop_column("georef_status")

    op.drop_index("ix_audit_models_audit_id", table_name="audit_models")
    op.drop_table("audit_models")
