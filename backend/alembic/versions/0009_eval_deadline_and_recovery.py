"""Add persistent deadline_at and recovery_count to evaluation_runs.

Revision ID: 0009_eval_deadline_and_recovery
Revises: 0008_worker_heartbeats
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009_eval_deadline_and_recovery"
down_revision: str | Sequence[str] | None = "0008_worker_heartbeats"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add deadline_at and recovery_count columns to evaluation_runs."""
    op.add_column(
        "evaluation_runs",
        sa.Column("recovery_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "evaluation_runs",
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Drop deadline_at and recovery_count from evaluation_runs."""
    with op.batch_alter_table("evaluation_runs") as batch_op:
        batch_op.drop_column("deadline_at")
        batch_op.drop_column("recovery_count")
