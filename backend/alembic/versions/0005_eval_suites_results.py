"""Create evaluation_datasets, evaluation_cases, evaluation_runs, evaluation_results.

Revision ID: 0005_eval_suites_results
Revises: 0004_tool_policies_audit
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_eval_suites_results"
down_revision: str | Sequence[str] | None = "0004_tool_policies_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create evaluation tables."""
    op.create_table(
        "evaluation_datasets",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_immutable", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", "version", name="uq_eval_dataset_name_version"),
    )
    op.create_index(
        op.f("ix_evaluation_datasets_name"),
        "evaluation_datasets",
        ["name"],
        unique=False,
    )

    op.create_table(
        "evaluation_cases",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("case_key", sa.String(length=120), nullable=False),
        sa.Column("input_prompt", sa.Text(), nullable=False),
        sa.Column("input_context", _JSON_VARIANT, nullable=False),
        sa.Column("expected_output", _JSON_VARIANT, nullable=True),
        sa.Column("assertions", _JSON_VARIANT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["evaluation_datasets.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_id", "case_key", name="uq_eval_case_dataset_key"),
    )
    op.create_index(
        op.f("ix_evaluation_cases_dataset_id"),
        "evaluation_cases",
        ["dataset_id"],
        unique=False,
    )

    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("dataset_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("dataset_version", sa.Integer(), nullable=False),
        sa.Column("agent_snapshot", _JSON_VARIANT, nullable=False),
        sa.Column("evaluator_config", _JSON_VARIANT, nullable=False),
        sa.Column("total_cases", sa.Integer(), nullable=False),
        sa.Column("completed_cases", sa.Integer(), nullable=False),
        sa.Column("passed_cases", sa.Integer(), nullable=False),
        sa.Column("failed_cases", sa.Integer(), nullable=False),
        sa.Column("pass_rate", sa.Float(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("costs_by_currency", _JSON_VARIANT, nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent_definitions.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["evaluation_datasets.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_eval_runs_agent_created",
        "evaluation_runs",
        ["agent_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_agent_id"),
        "evaluation_runs",
        ["agent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_created_at"),
        "evaluation_runs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_dataset_id"),
        "evaluation_runs",
        ["dataset_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_status"),
        "evaluation_runs",
        ["status"],
        unique=False,
    )

    op.create_table(
        "evaluation_results",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("evaluation_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("case_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("agent_run_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("score", sa.Numeric(precision=6, scale=4), nullable=True),
        sa.Column("failure_category", sa.String(length=64), nullable=True),
        sa.Column("details", _JSON_VARIANT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_run_id"],
            ["agent_runs.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["evaluation_cases.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_run_id"],
            ["evaluation_runs.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_eval_results_run_passed",
        "evaluation_results",
        ["evaluation_run_id", "passed"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_results_agent_run_id"),
        "evaluation_results",
        ["agent_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_results_case_id"),
        "evaluation_results",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_results_evaluation_run_id"),
        "evaluation_results",
        ["evaluation_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_results_failure_category"),
        "evaluation_results",
        ["failure_category"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_results_trace_id"),
        "evaluation_results",
        ["trace_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop evaluation tables."""
    op.drop_index(op.f("ix_evaluation_results_trace_id"), table_name="evaluation_results")
    op.drop_index(
        op.f("ix_evaluation_results_failure_category"),
        table_name="evaluation_results",
    )
    op.drop_index(
        op.f("ix_evaluation_results_evaluation_run_id"),
        table_name="evaluation_results",
    )
    op.drop_index(op.f("ix_evaluation_results_case_id"), table_name="evaluation_results")
    op.drop_index(
        op.f("ix_evaluation_results_agent_run_id"),
        table_name="evaluation_results",
    )
    op.drop_index("ix_eval_results_run_passed", table_name="evaluation_results")
    op.drop_table("evaluation_results")

    op.drop_index(op.f("ix_evaluation_runs_status"), table_name="evaluation_runs")
    op.drop_index(op.f("ix_evaluation_runs_dataset_id"), table_name="evaluation_runs")
    op.drop_index(op.f("ix_evaluation_runs_created_at"), table_name="evaluation_runs")
    op.drop_index(op.f("ix_evaluation_runs_agent_id"), table_name="evaluation_runs")
    op.drop_index("ix_eval_runs_agent_created", table_name="evaluation_runs")
    op.drop_table("evaluation_runs")

    op.drop_index(op.f("ix_evaluation_cases_dataset_id"), table_name="evaluation_cases")
    op.drop_table("evaluation_cases")

    op.drop_index(op.f("ix_evaluation_datasets_name"), table_name="evaluation_datasets")
    op.drop_table("evaluation_datasets")
