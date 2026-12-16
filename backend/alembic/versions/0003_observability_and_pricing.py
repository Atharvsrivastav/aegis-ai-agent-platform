"""Create execution_traces, execution_spans, and model_pricings tables.

Revision ID: 0003_observability_and_pricing
Revises: 0002_agent_definitions_and_runs
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_observability_and_pricing"
down_revision: str | Sequence[str] | None = "0002_agent_definitions_and_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create execution_traces, execution_spans, and model_pricings tables."""
    op.create_table(
        "execution_traces",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("pricing_source", sa.String(length=64), nullable=True),
        sa.Column("pricing_version", sa.String(length=64), nullable=True),
        sa.Column(
            "estimated_input_cost",
            sa.Numeric(precision=12, scale=6),
            nullable=True,
        ),
        sa.Column(
            "estimated_output_cost",
            sa.Numeric(precision=12, scale=6),
            nullable=True,
        ),
        sa.Column(
            "total_estimated_cost",
            sa.Numeric(precision=12, scale=6),
            nullable=True,
        ),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("metadata", _JSON_VARIANT, nullable=False),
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
        "ix_execution_traces_agent_started",
        "execution_traces",
        ["agent_id", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_execution_traces_provider_model",
        "execution_traces",
        ["provider", "model"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_traces_agent_id"),
        "execution_traces",
        ["agent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_traces_run_id"),
        "execution_traces",
        ["run_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_execution_traces_started_at"),
        "execution_traces",
        ["started_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_traces_status"),
        "execution_traces",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_traces_trace_id"),
        "execution_traces",
        ["trace_id"],
        unique=True,
    )

    op.create_table(
        "execution_spans",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("span_id", sa.String(length=32), nullable=False),
        sa.Column("parent_span_id", sa.String(length=32), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("operation_name", sa.String(length=64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("metadata", _JSON_VARIANT, nullable=False),
        sa.ForeignKeyConstraint(
            ["trace_id"],
            ["execution_traces.trace_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_execution_spans_trace_started",
        "execution_spans",
        ["trace_id", "started_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_spans_parent_span_id"),
        "execution_spans",
        ["parent_span_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_execution_spans_span_id"),
        "execution_spans",
        ["span_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_execution_spans_trace_id"),
        "execution_spans",
        ["trace_id"],
        unique=False,
    )

    op.create_table(
        "model_pricings",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("pricing_version", sa.String(length=64), nullable=False),
        sa.Column("pricing_source", sa.String(length=64), nullable=False),
        sa.Column(
            "input_cost_per_1m_tokens",
            sa.Numeric(precision=12, scale=6),
            nullable=False,
        ),
        sa.Column(
            "output_cost_per_1m_tokens",
            sa.Numeric(precision=12, scale=6),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider",
            "model_name",
            "pricing_version",
            name="uq_model_pricing_provider_model_version",
        ),
    )
    op.create_index(
        "ix_model_pricings_lookup",
        "model_pricings",
        ["provider", "model_name", "is_active", "effective_from"],
        unique=False,
    )


def downgrade() -> None:
    """Drop model_pricings, execution_spans, and execution_traces tables."""
    op.drop_index("ix_model_pricings_lookup", table_name="model_pricings")
    op.drop_table("model_pricings")

    op.drop_index(op.f("ix_execution_spans_trace_id"), table_name="execution_spans")
    op.drop_index(op.f("ix_execution_spans_span_id"), table_name="execution_spans")
    op.drop_index(op.f("ix_execution_spans_parent_span_id"), table_name="execution_spans")
    op.drop_index("ix_execution_spans_trace_started", table_name="execution_spans")
    op.drop_table("execution_spans")

    op.drop_index(op.f("ix_execution_traces_trace_id"), table_name="execution_traces")
    op.drop_index(op.f("ix_execution_traces_status"), table_name="execution_traces")
    op.drop_index(op.f("ix_execution_traces_started_at"), table_name="execution_traces")
    op.drop_index(op.f("ix_execution_traces_run_id"), table_name="execution_traces")
    op.drop_index(op.f("ix_execution_traces_agent_id"), table_name="execution_traces")
    op.drop_index("ix_execution_traces_provider_model", table_name="execution_traces")
    op.drop_index("ix_execution_traces_agent_started", table_name="execution_traces")
    op.drop_table("execution_traces")
