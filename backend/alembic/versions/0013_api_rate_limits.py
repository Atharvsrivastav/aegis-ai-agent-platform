"""Create api_rate_limits table for PostgreSQL-backed endpoint rate limiting.

Revision ID: 0013_api_rate_limits
Revises: 0012_tenant_resource_isolation
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_api_rate_limits"
down_revision: str | Sequence[str] | None = "0012_tenant_resource_isolation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create api_rate_limits table with constraints and indexes."""
    op.create_table(
        "api_rate_limits",
        sa.Column("bucket_key", sa.String(length=64), nullable=False),
        sa.Column("endpoint_group", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_api_rate_limits_organization_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_api_rate_limits_user_id",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_api_rate_limits_count_nonneg"),
        sa.PrimaryKeyConstraint("bucket_key"),
    )
    op.create_index(
        "ix_api_rate_limits_endpoint_group",
        "api_rate_limits",
        ["endpoint_group"],
    )
    op.create_index(
        "ix_api_rate_limits_organization_id",
        "api_rate_limits",
        ["organization_id"],
    )
    op.create_index(
        "ix_api_rate_limits_user_id",
        "api_rate_limits",
        ["user_id"],
    )
    op.create_index(
        "ix_api_rate_limits_window_expires_at",
        "api_rate_limits",
        ["window_expires_at"],
    )


def downgrade() -> None:
    """Drop api_rate_limits table (destroys persisted rate-limit counters)."""
    op.drop_index("ix_api_rate_limits_window_expires_at", table_name="api_rate_limits")
    op.drop_index("ix_api_rate_limits_user_id", table_name="api_rate_limits")
    op.drop_index("ix_api_rate_limits_organization_id", table_name="api_rate_limits")
    op.drop_index("ix_api_rate_limits_endpoint_group", table_name="api_rate_limits")
    op.drop_table("api_rate_limits")
