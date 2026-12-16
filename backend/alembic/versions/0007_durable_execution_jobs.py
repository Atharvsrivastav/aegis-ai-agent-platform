"""Create execution_jobs table for durable job orchestration.

Revision ID: 0007_durable_execution_jobs
Revises: 0006_eval_result_unique
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0007_durable_execution_jobs"
down_revision: str | Sequence[str] | None = "0006_eval_result_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create execution_jobs table with constraints and indexes."""
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.create_table(
        "execution_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("payload", json_type, nullable=False),
        sa.Column("result_reference", json_type, nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempts >= 0", name="ck_execution_jobs_attempts_nonneg"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_execution_jobs_max_attempts_pos"),
        sa.CheckConstraint(
            "status IN ('queued','scheduled','running','retrying',"
            "'succeeded','failed','cancelled','dead_letter')",
            name="ck_execution_jobs_status_valid",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_execution_jobs_idempotency_key"),
    )

    op.create_index("ix_execution_jobs_job_type", "execution_jobs", ["job_type"])
    op.create_index("ix_execution_jobs_status", "execution_jobs", ["status"])
    op.create_index("ix_execution_jobs_priority", "execution_jobs", ["priority"])
    op.create_index("ix_execution_jobs_scheduled_at", "execution_jobs", ["scheduled_at"])
    op.create_index("ix_execution_jobs_lease_expires_at", "execution_jobs", ["lease_expires_at"])
    op.create_index("ix_execution_jobs_worker_id", "execution_jobs", ["worker_id"])
    op.create_index("ix_execution_jobs_created_at", "execution_jobs", ["created_at"])
    op.create_index(
        "ix_execution_jobs_claimable",
        "execution_jobs",
        ["status", "scheduled_at", "priority"],
    )


def downgrade() -> None:
    """Drop execution_jobs table and indexes."""
    op.drop_index("ix_execution_jobs_claimable", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_created_at", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_worker_id", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_lease_expires_at", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_scheduled_at", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_priority", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_status", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_job_type", table_name="execution_jobs")
    op.drop_table("execution_jobs")
