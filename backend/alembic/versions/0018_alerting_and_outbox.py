"""Add alerting rules, events, webhook outbox, and attempt history with FORCE RLS.

Revision ID: 0018_alerting_and_outbox
Revises: 0017_rls_default_deny_api_role
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_alerting_and_outbox"
down_revision: str | None = "0017_rls_default_deny_api_role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "alert_rules",
    "alert_events",
    "webhook_deliveries",
    "webhook_delivery_attempts",
)


def upgrade() -> None:
    op.create_table(
        "alert_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("metric_type", sa.String(length=32), nullable=False),
        sa.Column("threshold", sa.Numeric(14, 6), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("window_mode", sa.String(length=24), nullable=False, server_default="rolling"),
        sa.Column("window_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column(
            "evaluation_interval_seconds", sa.Integer(), nullable=False, server_default="300"
        ),
        sa.Column("cooldown_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("min_sample_size", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("webhook_url", sa.String(length=512), nullable=True),
        sa.Column("webhook_secret_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("webhook_secret_key_id", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("next_eval_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_alert_rules_org_id"),
        sa.CheckConstraint(
            "metric_type IN ('cost_budget_usd', 'error_rate', 'eval_score_drop', 'worker_stale')",
            name="ck_alert_rules_metric_type",
        ),
        sa.CheckConstraint(
            "window_mode IN ('rolling', 'utc_calendar_day', 'utc_calendar_month')",
            name="ck_alert_rules_window_mode",
        ),
        sa.CheckConstraint("threshold >= 0", name="ck_alert_rules_threshold_non_negative"),
        sa.CheckConstraint("window_minutes >= 1", name="ck_alert_rules_window_minutes_positive"),
        sa.CheckConstraint(
            "evaluation_interval_seconds >= 60", name="ck_alert_rules_eval_interval_min"
        ),
        sa.CheckConstraint("cooldown_minutes >= 0", name="ck_alert_rules_cooldown_non_negative"),
        sa.CheckConstraint("min_sample_size >= 1", name="ck_alert_rules_min_sample_positive"),
    )
    op.create_index("ix_alert_rules_organization_id", "alert_rules", ["organization_id"])
    op.create_index("ix_alert_rules_org_active", "alert_rules", ["organization_id", "is_active"])
    op.create_index("ix_alert_rules_due", "alert_rules", ["is_active", "next_eval_at"])

    op.create_table(
        "alert_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rule_id", sa.Uuid(), nullable=True),
        sa.Column("dedup_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="firing"),
        sa.Column("observed_value", sa.Numeric(14, 6), nullable=False),
        sa.Column("threshold", sa.Numeric(14, 6), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_delivery_enqueued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_delivery_succeeded_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("organization_id", "id", name="uq_alert_events_org_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "rule_id"],
            ["alert_rules.organization_id", "alert_rules.id"],
            name="fk_alert_events_org_rule",
        ),
        sa.CheckConstraint("status IN ('firing', 'resolved')", name="ck_alert_events_status"),
    )
    op.create_index("ix_alert_events_organization_id", "alert_events", ["organization_id"])
    op.create_index("ix_alert_events_rule_id", "alert_events", ["rule_id"])
    op.create_index(
        "ix_alert_events_org_status", "alert_events", ["organization_id", "status", "triggered_at"]
    )
    op.create_index(
        "uq_alert_events_active_dedup",
        "alert_events",
        ["organization_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'firing'"),
        sqlite_where=sa.text("status = 'firing'"),
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("notification_kind", sa.String(length=16), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "id", name="uq_webhook_deliveries_org_id"),
        sa.ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["alert_events.organization_id", "alert_events.id"],
            ondelete="CASCADE",
            name="fk_webhook_deliveries_org_event",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'retrying', 'delivered', 'dead_letter')",
            name="ck_webhook_deliveries_status",
        ),
        sa.CheckConstraint(
            "notification_kind IN ('initial', 'reminder', 'resolved')",
            name="ck_webhook_deliveries_kind",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_webhook_deliveries_attempt_non_negative"),
        sa.UniqueConstraint("idempotency_key", name="uq_webhook_deliveries_idempotency_key"),
    )
    op.create_index(
        "ix_webhook_deliveries_organization_id", "webhook_deliveries", ["organization_id"]
    )
    op.create_index("ix_webhook_deliveries_event_id", "webhook_deliveries", ["event_id"])
    op.create_index(
        "ix_webhook_deliveries_org_status", "webhook_deliveries", ["organization_id", "status"]
    )
    op.create_index("ix_webhook_deliveries_due", "webhook_deliveries", ["status", "next_attempt_at"])

    op.create_table(
        "webhook_delivery_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "delivery_id"],
            ["webhook_deliveries.organization_id", "webhook_deliveries.id"],
            ondelete="CASCADE",
            name="fk_webhook_attempts_org_delivery",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_webhook_attempts_number_positive"),
        sa.UniqueConstraint(
            "delivery_id", "attempt_number", name="uq_webhook_attempts_delivery_number"
        ),
    )
    op.create_index(
        "ix_webhook_delivery_attempts_organization_id",
        "webhook_delivery_attempts",
        ["organization_id"],
    )
    op.create_index(
        "ix_webhook_delivery_attempts_delivery_id", "webhook_delivery_attempts", ["delivery_id"]
    )
    op.create_index(
        "ix_webhook_attempts_org_delivery",
        "webhook_delivery_attempts",
        ["organization_id", "delivery_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        for table in _RLS_TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"""
                CREATE POLICY {table}_tenant_isolation ON {table}
                USING (public._aegis_rls_org_allowed(organization_id))
                WITH CHECK (public._aegis_rls_org_allowed(organization_id))
                """
            )
            op.execute(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aegis_api') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {table} TO aegis_api;
                    END IF;
                END $$;
                """
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in reversed(_RLS_TABLES):
            op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.drop_table("webhook_delivery_attempts")
    op.drop_table("webhook_deliveries")
    op.drop_table("alert_events")
    op.drop_table("alert_rules")
