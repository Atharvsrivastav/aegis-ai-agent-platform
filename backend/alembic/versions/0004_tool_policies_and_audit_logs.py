"""Create tool_policies and tool_audit_logs tables.

Revision ID: 0004_tool_policies_and_audit_logs
Revises: 0003_observability_and_pricing
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004_tool_policies_and_audit_logs"
down_revision: str | Sequence[str] | None = "0003_observability_and_pricing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create tool_policies and tool_audit_logs tables."""
    op.create_table(
        "tool_policies",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tool_name", sa.String(length=120), nullable=False),
        sa.Column("effect", sa.String(length=16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("max_calls_per_run", sa.Integer(), nullable=False),
        sa.Column("argument_constraints", _JSON_VARIANT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent_definitions.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "agent_id",
            "tool_name",
            name="uq_tool_policy_agent_tool",
        ),
    )
    op.create_index(
        "ix_tool_policies_agent_active",
        "tool_policies",
        ["agent_id", "is_active"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_policies_agent_id"),
        "tool_policies",
        ["agent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_policies_tool_name"),
        "tool_policies",
        ["tool_name"],
        unique=False,
    )

    op.create_table(
        "tool_audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("tool_name", sa.String(length=120), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("arguments_summary", _JSON_VARIANT, nullable=False),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent_definitions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["agent_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_tool_audit_logs_agent_created",
        "tool_audit_logs",
        ["agent_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_tool_audit_logs_run_created",
        "tool_audit_logs",
        ["run_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_agent_id"),
        "tool_audit_logs",
        ["agent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_created_at"),
        "tool_audit_logs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_decision"),
        "tool_audit_logs",
        ["decision"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_run_id"),
        "tool_audit_logs",
        ["run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_tool_name"),
        "tool_audit_logs",
        ["tool_name"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_audit_logs_trace_id"),
        "tool_audit_logs",
        ["trace_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop tool_audit_logs and tool_policies tables."""
    op.drop_index(op.f("ix_tool_audit_logs_trace_id"), table_name="tool_audit_logs")
    op.drop_index(op.f("ix_tool_audit_logs_tool_name"), table_name="tool_audit_logs")
    op.drop_index(op.f("ix_tool_audit_logs_run_id"), table_name="tool_audit_logs")
    op.drop_index(op.f("ix_tool_audit_logs_decision"), table_name="tool_audit_logs")
    op.drop_index(op.f("ix_tool_audit_logs_created_at"), table_name="tool_audit_logs")
    op.drop_index(op.f("ix_tool_audit_logs_agent_id"), table_name="tool_audit_logs")
    op.drop_index("ix_tool_audit_logs_run_created", table_name="tool_audit_logs")
    op.drop_index("ix_tool_audit_logs_agent_created", table_name="tool_audit_logs")
    op.drop_table("tool_audit_logs")

    op.drop_index(op.f("ix_tool_policies_tool_name"), table_name="tool_policies")
    op.drop_index(op.f("ix_tool_policies_agent_id"), table_name="tool_policies")
    op.drop_index("ix_tool_policies_agent_active", table_name="tool_policies")
    op.drop_table("tool_policies")
