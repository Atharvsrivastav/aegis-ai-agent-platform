"""Create tenant-scoped append-only security_audit_logs table.

Revision ID: 0014_security_audit_logs
Revises: 0013_api_rate_limits
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0014_security_audit_logs"
down_revision: str | Sequence[str] | None = "0013_api_rate_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create security_audit_logs table with tenant FK and indexes."""
    op.create_table(
        "security_audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=True),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("safe_metadata", _JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_security_audit_logs_organization_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_security_audit_logs_actor_user_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_security_audit_logs_organization_id",
        "security_audit_logs",
        ["organization_id"],
    )
    op.create_index(
        "ix_security_audit_logs_actor_user_id",
        "security_audit_logs",
        ["actor_user_id"],
    )
    op.create_index(
        "ix_security_audit_logs_event_type",
        "security_audit_logs",
        ["event_type"],
    )
    op.create_index(
        "ix_security_audit_logs_request_id",
        "security_audit_logs",
        ["request_id"],
    )
    op.create_index(
        "ix_security_audit_logs_created_at",
        "security_audit_logs",
        ["created_at"],
    )
    op.create_index(
        "ix_security_audit_logs_org_created",
        "security_audit_logs",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_security_audit_logs_org_event_created",
        "security_audit_logs",
        ["organization_id", "event_type", "created_at"],
    )


def downgrade() -> None:
    """Drop security_audit_logs table (destroys persisted audit trail)."""
    op.drop_index("ix_security_audit_logs_org_event_created", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_org_created", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_created_at", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_request_id", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_event_type", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_actor_user_id", table_name="security_audit_logs")
    op.drop_index("ix_security_audit_logs_organization_id", table_name="security_audit_logs")
    op.drop_table("security_audit_logs")
