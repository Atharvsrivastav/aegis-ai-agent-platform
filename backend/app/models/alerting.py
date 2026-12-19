"""SQLAlchemy ORM models for proactive alerting, cost-budget monitoring, and webhook outbox."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AlertRule(Base):
    """Tenant-scoped alert rule configuration for cost budgets, error rates, evals, and workers."""

    __tablename__ = "alert_rules"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_alert_rules_org_id"),
        CheckConstraint(
            "metric_type IN ('cost_budget_usd', 'error_rate', 'eval_score_drop', 'worker_stale')",
            name="ck_alert_rules_metric_type",
        ),
        CheckConstraint(
            "window_mode IN ('rolling', 'utc_calendar_day', 'utc_calendar_month')",
            name="ck_alert_rules_window_mode",
        ),
        CheckConstraint("threshold >= 0", name="ck_alert_rules_threshold_non_negative"),
        CheckConstraint("window_minutes >= 1", name="ck_alert_rules_window_minutes_positive"),
        CheckConstraint(
            "evaluation_interval_seconds >= 60",
            name="ck_alert_rules_eval_interval_min",
        ),
        CheckConstraint("cooldown_minutes >= 0", name="ck_alert_rules_cooldown_non_negative"),
        CheckConstraint("min_sample_size >= 1", name="ck_alert_rules_min_sample_positive"),
        Index("ix_alert_rules_org_active", "organization_id", "is_active"),
        Index("ix_alert_rules_due", "is_active", "next_eval_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    metric_type: Mapped[str] = mapped_column(String(32), nullable=False)
    threshold: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    window_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="rolling")
    window_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    evaluation_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=300)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    min_sample_size: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    webhook_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    webhook_secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    webhook_secret_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    next_eval_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class AlertEvent(Base):
    """Incident lifecycle record (firing -> resolved) with separate delivery timestamps.

    Cooldown policy: ``last_delivery_enqueued_at`` prevents concurrent duplicate reminders while
    a delivery is in flight; ``last_delivery_succeeded_at`` tracks confirmed delivery so a failed
    webhook does not silently suppress future notifications indefinitely.
    """

    __tablename__ = "alert_events"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_alert_events_org_id"),
        ForeignKeyConstraint(
            ["organization_id", "rule_id"],
            ["alert_rules.organization_id", "alert_rules.id"],
            name="fk_alert_events_org_rule",
        ),
        CheckConstraint("status IN ('firing', 'resolved')", name="ck_alert_events_status"),
        Index("ix_alert_events_org_status", "organization_id", "status", "triggered_at"),
        Index(
            "uq_alert_events_active_dedup",
            "organization_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("status = 'firing'"),
            sqlite_where=text("status = 'firing'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rule_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="firing")
    observed_value: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    threshold: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_delivery_enqueued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_delivery_succeeded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WebhookDelivery(Base):
    """Durable transactional outbox record for a single logical alert notification."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_webhook_deliveries_org_id"),
        ForeignKeyConstraint(
            ["organization_id", "event_id"],
            ["alert_events.organization_id", "alert_events.id"],
            ondelete="CASCADE",
            name="fk_webhook_deliveries_org_event",
        ),
        CheckConstraint(
            "status IN ('pending', 'retrying', 'delivered', 'dead_letter')",
            name="ck_webhook_deliveries_status",
        ),
        CheckConstraint(
            "notification_kind IN ('initial', 'reminder', 'resolved')",
            name="ck_webhook_deliveries_kind",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_webhook_deliveries_attempt_non_negative"),
        UniqueConstraint("idempotency_key", name="uq_webhook_deliveries_idempotency_key"),
        Index("ix_webhook_deliveries_org_status", "organization_id", "status"),
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    notification_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class WebhookDeliveryAttempt(Base):
    """Append-only attempt history entry for a WebhookDelivery."""

    __tablename__ = "webhook_delivery_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "delivery_id"],
            ["webhook_deliveries.organization_id", "webhook_deliveries.id"],
            ondelete="CASCADE",
            name="fk_webhook_attempts_org_delivery",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_webhook_attempts_number_positive"),
        UniqueConstraint(
            "delivery_id", "attempt_number", name="uq_webhook_attempts_delivery_number"
        ),
        Index("ix_webhook_attempts_org_delivery", "organization_id", "delivery_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    delivery_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "delivery_id": str(self.delivery_id),
            "attempt_number": self.attempt_number,
            "http_status": self.http_status,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
            "attempted_at": self.attempted_at.isoformat(),
        }
