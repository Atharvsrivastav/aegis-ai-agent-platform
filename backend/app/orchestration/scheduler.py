"""Idempotent periodic enqueue sweeps for alerting, webhook delivery, and retention jobs.

Designed to run inside the existing PostgreSQL-backed durable worker loop using
``FOR UPDATE SKIP LOCKED`` and per-organization ``idempotency_key`` uniqueness so multiple
concurrent workers never create duplicate jobs or overlapping sweeps.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.alerting import AlertRule, WebhookDelivery
from app.orchestration.queue import enqueue_job
from app.orchestration.schemas import JobSubmitRequest

logger = logging.getLogger(__name__)


def _ensure_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def enqueue_due_alert_evaluations(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 50,
    commit: bool = True,
) -> int:
    """Enqueue alert_evaluation jobs for due active rules; safe under concurrent workers."""
    current = _ensure_utc(now)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        enqueued = int(
            db.execute(
                text(
                    "SELECT public.aegis_scheduler_enqueue_due_alert_evaluations(:now, :limit)"
                ),
                {"now": current, "limit": limit},
            ).scalar_one()
        )
        if commit:
            db.commit()
        if enqueued:
            logger.info("scheduler.alert_evaluations_enqueued count=%d", enqueued)
        return enqueued
    stmt = (
        select(AlertRule)
        .where(
            AlertRule.is_active.is_(True),
            AlertRule.next_eval_at <= current,
        )
        .order_by(AlertRule.next_eval_at.asc())
        .limit(limit)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    due_rules = db.execute(stmt).scalars().all()
    enqueued = 0
    for rule in due_rules:
        interval = max(int(rule.evaluation_interval_seconds), 60)
        bucket = int(current.timestamp() // interval)
        idem_key = f"alert_eval:{rule.id}:{bucket}"
        _, created = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="alert_evaluation",
                payload={"rule_id": str(rule.id)},
                idempotency_key=idem_key,
                max_attempts=3,
            ),
            organization_id=rule.organization_id,
            validate_resources=False,
            now=current,
        )
        rule.next_eval_at = current + timedelta(seconds=interval)
        if created:
            enqueued += 1

    if commit:
        db.commit()
    if enqueued:
        logger.info("scheduler.alert_evaluations_enqueued count=%d", enqueued)
    return enqueued


def enqueue_due_webhook_deliveries(
    db: Session,
    *,
    now: datetime | None = None,
    limit: int = 50,
    commit: bool = True,
) -> int:
    """Enqueue webhook_delivery jobs for due pending/retrying outbox rows."""
    current = _ensure_utc(now)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        enqueued = int(
            db.execute(
                text(
                    "SELECT public.aegis_scheduler_enqueue_due_webhook_deliveries(:now, :limit)"
                ),
                {"now": current, "limit": limit},
            ).scalar_one()
        )
        if commit:
            db.commit()
        if enqueued:
            logger.info("scheduler.webhook_deliveries_enqueued count=%d", enqueued)
        return enqueued
    stmt = (
        select(WebhookDelivery)
        .where(
            WebhookDelivery.status.in_(("pending", "retrying")),
            WebhookDelivery.next_attempt_at <= current,
        )
        .order_by(WebhookDelivery.next_attempt_at.asc())
        .limit(limit)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    due_deliveries = db.execute(stmt).scalars().all()
    enqueued = 0
    for delivery in due_deliveries:
        next_attempt = int(delivery.attempt_count) + 1
        idem_key = f"webhook_del:{delivery.id}:att:{next_attempt}"
        _, created = enqueue_job(
            db,
            JobSubmitRequest(
                job_type="webhook_delivery",
                payload={"delivery_id": str(delivery.id)},
                idempotency_key=idem_key,
                max_attempts=1,
            ),
            organization_id=delivery.organization_id,
            validate_resources=False,
            now=current,
        )
        if created:
            enqueued += 1

    if commit:
        db.commit()
    if enqueued:
        logger.info("scheduler.webhook_deliveries_enqueued count=%d", enqueued)
    return enqueued


def enqueue_due_retention_cleanup(
    db: Session,
    *,
    organization_id: uuid.UUID,
    now: datetime | None = None,
    rate_limit_retention_hours: int = 24,
    commit: bool = True,
) -> bool:
    """Enqueue at most one retention_cleanup job per UTC day for the given organization."""
    current = _ensure_utc(now)
    day_bucket = current.strftime("%Y-%m-%d")
    idem_key = f"retention_cleanup:{day_bucket}"
    _, created = enqueue_job(
        db,
        JobSubmitRequest(
            job_type="retention_cleanup",
            payload={"rate_limit_retention_hours": rate_limit_retention_hours},
            idempotency_key=idem_key,
            max_attempts=2,
        ),
        organization_id=organization_id,
        validate_resources=False,
        now=current,
    )
    if commit:
        db.commit()
    if created:
        logger.info("scheduler.retention_cleanup_enqueued day=%s", day_bucket)
    return created
