"""Add organization_id ownership, backfill legacy-default, and scope unique constraints.

Revision ID: 0012_tenant_resource_isolation
Revises: 0011_identity_org_foundation
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_tenant_resource_isolation"
down_revision: str | Sequence[str] | None = "0011_identity_org_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_TABLES: tuple[str, ...] = (
    "agent_definitions",
    "agent_runs",
    "execution_traces",
    "tool_policies",
    "tool_audit_logs",
    "evaluation_datasets",
    "evaluation_runs",
    "execution_jobs",
)


def _get_legacy_org_id(conn: sa.Connection) -> object:
    legacy_id = conn.execute(
        sa.text("SELECT id FROM organizations WHERE slug = 'legacy-default'")
    ).scalar()
    if legacy_id is None:
        raise RuntimeError(
            "Controlled 'legacy-default' organization not found; cannot backfill safely."
        )
    return legacy_id


def upgrade() -> None:
    """Add nullable organization_id, backfill legacy-default, verify, and enforce NOT NULL."""
    conn = op.get_bind()
    legacy_org_id = _get_legacy_org_id(conn)

    # 1. Add nullable organization_id columns
    for table_name in _TENANT_TABLES:
        op.add_column(
            table_name,
            sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=True),
        )

    # 2. Backfill existing records to legacy-default and verify zero unassigned rows
    for table_name in _TENANT_TABLES:
        conn.execute(
            sa.text(
                f"UPDATE {table_name} SET organization_id = :org_id "
                "WHERE organization_id IS NULL"
            ),
            {"org_id": legacy_org_id},
        )
        remaining_null = conn.execute(
            sa.text(f"SELECT COUNT(*) FROM {table_name} WHERE organization_id IS NULL")
        ).scalar()
        if int(remaining_null or 0) != 0:
            raise RuntimeError(
                f"Backfill integrity check failed for {table_name}: NULL organization_id remains."
            )

    # 3. Enforce NOT NULL, foreign keys, indexes, and organization-scoped unique constraints
    with op.batch_alter_table("agent_definitions") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_agent_definitions_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_agent_definitions_organization_id", ["organization_id"])
        batch_op.drop_index("ix_agent_definitions_name")
        batch_op.create_index("ix_agent_definitions_name", ["name"], unique=False)
        batch_op.create_unique_constraint(
            "uq_agent_definitions_org_name",
            ["organization_id", "name"],
        )

    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_agent_runs_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_agent_runs_organization_id", ["organization_id"])
        batch_op.create_index("ix_agent_runs_org_created", ["organization_id", "created_at"])

    with op.batch_alter_table("execution_traces") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_execution_traces_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_execution_traces_organization_id", ["organization_id"])
        batch_op.create_index(
            "ix_execution_traces_org_started",
            ["organization_id", "started_at"],
        )

    with op.batch_alter_table("tool_policies") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_tool_policies_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_tool_policies_organization_id", ["organization_id"])
        batch_op.create_index("ix_tool_policies_org_agent", ["organization_id", "agent_id"])

    with op.batch_alter_table("tool_audit_logs") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_tool_audit_logs_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_tool_audit_logs_organization_id", ["organization_id"])
        batch_op.create_index(
            "ix_tool_audit_logs_org_created",
            ["organization_id", "created_at"],
        )

    with op.batch_alter_table("evaluation_datasets") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_evaluation_datasets_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_evaluation_datasets_organization_id", ["organization_id"])
        batch_op.drop_constraint("uq_eval_dataset_name_version", type_="unique")
        batch_op.create_unique_constraint(
            "uq_eval_dataset_org_name_version",
            ["organization_id", "name", "version"],
        )

    with op.batch_alter_table("evaluation_runs") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_evaluation_runs_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_evaluation_runs_organization_id", ["organization_id"])
        batch_op.create_index("ix_eval_runs_org_created", ["organization_id", "created_at"])

    with op.batch_alter_table("execution_jobs") as batch_op:
        batch_op.alter_column("organization_id", existing_type=sa.Uuid(as_uuid=True), nullable=False)
        batch_op.create_foreign_key(
            "fk_execution_jobs_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_index("ix_execution_jobs_organization_id", ["organization_id"])
        batch_op.create_index(
            "ix_execution_jobs_org_status_created",
            ["organization_id", "status", "created_at"],
        )
        batch_op.drop_constraint("uq_execution_jobs_idempotency_key", type_="unique")
        batch_op.create_unique_constraint(
            "uq_execution_jobs_org_idempotency",
            ["organization_id", "idempotency_key"],
        )


def downgrade() -> None:
    """Revert tenant organization_id columns and restore global unique constraints."""
    with op.batch_alter_table("execution_jobs") as batch_op:
        batch_op.drop_constraint("uq_execution_jobs_org_idempotency", type_="unique")
        batch_op.create_unique_constraint("uq_execution_jobs_idempotency_key", ["idempotency_key"])
        batch_op.drop_index("ix_execution_jobs_org_status_created")
        batch_op.drop_index("ix_execution_jobs_organization_id")
        batch_op.drop_constraint("fk_execution_jobs_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("evaluation_runs") as batch_op:
        batch_op.drop_index("ix_eval_runs_org_created")
        batch_op.drop_index("ix_evaluation_runs_organization_id")
        batch_op.drop_constraint("fk_evaluation_runs_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("evaluation_datasets") as batch_op:
        batch_op.drop_constraint("uq_eval_dataset_org_name_version", type_="unique")
        batch_op.create_unique_constraint("uq_eval_dataset_name_version", ["name", "version"])
        batch_op.drop_index("ix_evaluation_datasets_organization_id")
        batch_op.drop_constraint("fk_evaluation_datasets_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("tool_audit_logs") as batch_op:
        batch_op.drop_index("ix_tool_audit_logs_org_created")
        batch_op.drop_index("ix_tool_audit_logs_organization_id")
        batch_op.drop_constraint("fk_tool_audit_logs_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("tool_policies") as batch_op:
        batch_op.drop_index("ix_tool_policies_org_agent")
        batch_op.drop_index("ix_tool_policies_organization_id")
        batch_op.drop_constraint("fk_tool_policies_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("execution_traces") as batch_op:
        batch_op.drop_index("ix_execution_traces_org_started")
        batch_op.drop_index("ix_execution_traces_organization_id")
        batch_op.drop_constraint("fk_execution_traces_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("agent_runs") as batch_op:
        batch_op.drop_index("ix_agent_runs_org_created")
        batch_op.drop_index("ix_agent_runs_organization_id")
        batch_op.drop_constraint("fk_agent_runs_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")

    with op.batch_alter_table("agent_definitions") as batch_op:
        batch_op.drop_constraint("uq_agent_definitions_org_name", type_="unique")
        batch_op.drop_index("ix_agent_definitions_name")
        batch_op.create_index("ix_agent_definitions_name", ["name"], unique=True)
        batch_op.drop_index("ix_agent_definitions_organization_id")
        batch_op.drop_constraint("fk_agent_definitions_organization_id", type_="foreignkey")
        batch_op.drop_column("organization_id")
