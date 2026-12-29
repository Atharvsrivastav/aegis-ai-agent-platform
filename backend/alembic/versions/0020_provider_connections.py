"""M10.1: Organization-scoped provider_connections table, RLS, and agent link."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0020_provider_connections"
down_revision: str | None = "0019_scheduler_rpcs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    json_type = (
        postgresql.JSONB(astext_type=sa.Text())
        if bind.dialect.name == "postgresql"
        else sa.JSON()
    )

    op.create_table(
        "provider_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("auth_mode", sa.String(length=16), nullable=False),
        sa.Column("encrypted_credentials", sa.LargeBinary(), nullable=True),
        sa.Column("encryption_key_id", sa.String(length=32), nullable=True),
        sa.Column("credential_hint", sa.String(length=64), nullable=True),
        sa.Column("config", json_type, nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("discovered_models", json_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_provider_connections_org_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_provider_connections_org_name"),
        sa.CheckConstraint(
            "auth_mode IN ('env_managed', 'byok')",
            name="ck_provider_connections_auth_mode",
        ),
        sa.CheckConstraint(
            "status IN ('untested', 'healthy', 'error', 'revoked')",
            name="ck_provider_connections_status",
        ),
    )
    op.create_index(
        "ix_provider_connections_organization_id",
        "provider_connections",
        ["organization_id"],
    )
    op.create_index(
        "ix_provider_connections_org_provider",
        "provider_connections",
        ["organization_id", "provider"],
    )

    op.add_column(
        "agent_definitions",
        sa.Column("provider_connection_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "agent_definitions",
        sa.Column(
            "validation_status",
            sa.String(length=32),
            nullable=False,
            server_default="unvalidated",
        ),
    )
    op.create_index(
        "ix_agent_definitions_provider_connection_id",
        "agent_definitions",
        ["provider_connection_id"],
    )
    with op.batch_alter_table("agent_definitions") as batch_op:
        batch_op.create_foreign_key(
            "fk_agent_definitions_org_provider_conn",
            "provider_connections",
            ["organization_id", "provider_connection_id"],
            ["organization_id", "id"],
            ondelete="RESTRICT",
        )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE provider_connections ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE provider_connections FORCE ROW LEVEL SECURITY")
        op.execute(
            """
            CREATE POLICY provider_connections_tenant_isolation ON provider_connections
            USING (public._aegis_rls_org_allowed(organization_id))
            WITH CHECK (public._aegis_rls_org_allowed(organization_id))
            """
        )
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_app') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE provider_connections TO aegis_app;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_worker_exec') THEN
                    GRANT SELECT ON TABLE provider_connections TO aegis_worker_exec;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP POLICY IF EXISTS provider_connections_tenant_isolation ON provider_connections"
        )
    with op.batch_alter_table("agent_definitions") as batch_op:
        batch_op.drop_constraint(
            "fk_agent_definitions_org_provider_conn",
            type_="foreignkey",
        )
    op.drop_index("ix_agent_definitions_provider_connection_id", table_name="agent_definitions")
    op.drop_column("agent_definitions", "validation_status")
    op.drop_column("agent_definitions", "provider_connection_id")
    op.drop_index("ix_provider_connections_org_provider", table_name="provider_connections")
    op.drop_index("ix_provider_connections_organization_id", table_name="provider_connections")
    op.drop_table("provider_connections")
