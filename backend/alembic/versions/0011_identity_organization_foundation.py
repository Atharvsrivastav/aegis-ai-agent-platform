"""Create organizations, users, organization_memberships, and extend console_sessions.

Revision ID: 0011_identity_organization_foundation
Revises: 0010_console_auth_state
Create Date: 2026-12-17
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0011_identity_organization_foundation"
down_revision: str | Sequence[str] | None = "0010_console_auth_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add M7.1 identity tables, legacy org placeholder, and bind console_sessions."""
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("is_legacy", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active','suspended','archived')",
            name="ck_organizations_status_valid",
        ),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=True)
    op.create_index("ix_organizations_status", "organizations", ["status"])

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active','inactive','suspended')",
            name="ck_users_status_valid",
        ),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_status", "users", ["status"])

    op.create_table(
        "organization_memberships",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_membership_org_user"),
        sa.CheckConstraint(
            "role IN ('owner','admin','developer','viewer')",
            name="ck_org_memberships_role_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active','suspended','revoked')",
            name="ck_org_memberships_status_valid",
        ),
    )
    op.create_index(
        "ix_organization_memberships_organization_id",
        "organization_memberships",
        ["organization_id"],
    )
    op.create_index(
        "ix_organization_memberships_user_id",
        "organization_memberships",
        ["user_id"],
    )
    op.create_index(
        "ix_org_memberships_org_role_status",
        "organization_memberships",
        ["organization_id", "role", "status"],
    )

    # Invalidate pre-M7 anonymous console sessions that cannot be bound to a user.
    op.execute(sa.text("DELETE FROM console_sessions"))

    with op.batch_alter_table("console_sessions") as batch_op:
        batch_op.add_column(sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(
            sa.Column("active_organization_id", sa.Uuid(as_uuid=True), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_console_sessions_user_id",
            "users",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_foreign_key(
            "fk_console_sessions_active_org_id",
            "organizations",
            ["active_organization_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_console_sessions_user_id", ["user_id"])
        batch_op.create_index(
            "ix_console_sessions_active_organization_id",
            ["active_organization_id"],
        )

    # Create controlled legacy organization for existing pre-M7 data (backfilled in M7.2).
    now = datetime.now(UTC)
    orgs_table = sa.table(
        "organizations",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String()),
        sa.column("slug", sa.String()),
        sa.column("status", sa.String()),
        sa.column("is_legacy", sa.Boolean()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        orgs_table.insert().values(
            id=uuid.uuid4(),
            name="Legacy Default Organization",
            slug="legacy-default",
            status="active",
            is_legacy=True,
            created_at=now,
            updated_at=now,
        )
    )


def downgrade() -> None:
    """Revert M7.1 identity tables and console_sessions extensions."""
    with op.batch_alter_table("console_sessions") as batch_op:
        batch_op.drop_index("ix_console_sessions_active_organization_id")
        batch_op.drop_index("ix_console_sessions_user_id")
        batch_op.drop_constraint("fk_console_sessions_active_org_id", type_="foreignkey")
        batch_op.drop_constraint("fk_console_sessions_user_id", type_="foreignkey")
        batch_op.drop_column("active_organization_id")
        batch_op.drop_column("user_id")

    op.drop_index("ix_org_memberships_org_role_status", table_name="organization_memberships")
    op.drop_index("ix_organization_memberships_user_id", table_name="organization_memberships")
    op.drop_index(
        "ix_organization_memberships_organization_id",
        table_name="organization_memberships",
    )
    op.drop_table("organization_memberships")

    op.drop_index("ix_users_status", table_name="users")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")

    op.drop_index("ix_organizations_status", table_name="organizations")
    op.drop_index("ix_organizations_slug", table_name="organizations")
    op.drop_table("organizations")
