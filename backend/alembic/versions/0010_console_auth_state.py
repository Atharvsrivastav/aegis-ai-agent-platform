"""Create console_sessions and login_rate_limits tables.

Revision ID: 0010_console_auth_state
Revises: 0009_eval_deadline_and_recovery
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010_console_auth_state"
down_revision: str | Sequence[str] | None = "0009_eval_deadline_and_recovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create console_sessions and login_rate_limits tables."""
    op.create_table(
        "console_sessions",
        sa.Column("session_id_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("session_id_hash"),
    )
    op.create_index("ix_console_sessions_expires_at", "console_sessions", ["expires_at"])
    op.create_index("ix_console_sessions_revoked_at", "console_sessions", ["revoked_at"])

    op.create_table(
        "login_rate_limits",
        sa.Column("client_hash", sa.String(length=64), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("client_hash"),
    )
    op.create_index(
        "ix_login_rate_limits_blocked_until",
        "login_rate_limits",
        ["blocked_until"],
    )


def downgrade() -> None:
    """Drop console_sessions and login_rate_limits tables."""
    op.drop_index("ix_login_rate_limits_blocked_until", table_name="login_rate_limits")
    op.drop_table("login_rate_limits")
    op.drop_index("ix_console_sessions_revoked_at", table_name="console_sessions")
    op.drop_index("ix_console_sessions_expires_at", table_name="console_sessions")
    op.drop_table("console_sessions")
