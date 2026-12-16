"""Create agent_definitions and agent_runs tables.

Revision ID: 0002_agent_definitions_and_runs
Revises: 0001_baseline
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_agent_definitions_and_runs"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create agent_definitions and agent_runs tables."""
    op.create_table(
        "agent_definitions",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("model_provider", sa.String(length=32), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("configuration", _JSON_VARIANT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(
        op.f("ix_agent_definitions_name"),
        "agent_definitions",
        ["name"],
        unique=True,
    )

    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("input", _JSON_VARIANT, nullable=False),
        sa.Column("output", _JSON_VARIANT, nullable=True),
        sa.Column("error", _JSON_VARIANT, nullable=True),
        sa.Column("token_usage", _JSON_VARIANT, nullable=True),
        sa.Column("estimated_cost", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent_definitions.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_agent_runs_agent_id"),
        "agent_runs",
        ["agent_id"],
        unique=False,
    )
    op.create_index(
        "ix_agent_runs_agent_id_created_at",
        "agent_runs",
        ["agent_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_agent_runs_created_at"),
        "agent_runs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_agent_runs_status"),
        "agent_runs",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop agent_runs and agent_definitions tables."""
    op.drop_index(op.f("ix_agent_runs_status"), table_name="agent_runs")
    op.drop_index(op.f("ix_agent_runs_created_at"), table_name="agent_runs")
    op.drop_index("ix_agent_runs_agent_id_created_at", table_name="agent_runs")
    op.drop_index(op.f("ix_agent_runs_agent_id"), table_name="agent_runs")
    op.drop_table("agent_runs")

    op.drop_index(op.f("ix_agent_definitions_name"), table_name="agent_definitions")
    op.drop_table("agent_definitions")
