"""Proactive alerting metric evaluation, incident lifecycle, and durable outbox delivery."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.webhook_crypto import compute_webhook_signature, decrypt_webhook_secret
from app.models.agent import AgentRun
from app.models.alerting import (
    AlertEvent,
    AlertRule,
    WebhookDelivery,
    WebhookDeliveryAttempt,
)
from app.models.evaluation import EvaluationResult, EvaluationRun
from app.models.observability import ExecutionTrace
from app.orchestration.models import WorkerHeartbeat
from app.services.webhook_ssrf import WebhookHttpResult, send_webhook_post

MAX_WEBHOOK_ATTEMPTS = 5
_RETRY_BACKOFF_SECONDS = (30, 120, 600, 1800, 7200)


@dataclass(frozen=True)
class EvaluationResultSummary:
    """Outcome of evaluating a single AlertRule against live tenant data."""

    rule_id: uuid.UUID
    status: str  # "firing", "resolved", "skipped"
    observed_value: Decimal | None
    reason: str | None = None
    event_id: uuid.UUID | None = None
    delivery_id: uuid.UUID | None = None


def compute_window_bounds(
    now: datetime,
    window_mode: str,
    window_minutes: int,
) -> tuple[datetime, datetime]:
    """Return UTC [window_start, window_end) for rolling or calendar window modes."""
    utc_now = now.astimezone(UTC)
    if window_mode == "utc_calendar_day":
        start = utc_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, utc_now
    if window_mode == "utc_calendar_month":
        start = utc_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start, utc_now
    return utc_now - timedelta(minutes=window_minutes), utc_now


def evaluate_cost_budget(
    db: Session,
    organization_id: uuid.UUID,
    rule: AlertRule,
    now: datetime,
) -> tuple[Decimal | None, str | None]:
    """Sum priced ExecutionTrace estimated costs matching rule.currency strictly (never mixed)."""
    if not rule.currency:
        return None, "missing_currency"
    start, end = compute_window_bounds(now, rule.window_mode, rule.window_minutes)
    total = db.execute(
        select(func.coalesce(func.sum(ExecutionTrace.total_estimated_cost), Decimal("0"))).where(
            ExecutionTrace.organization_id == organization_id,
            ExecutionTrace.currency == rule.currency,
            ExecutionTrace.total_estimated_cost.is_not(None),
            ExecutionTrace.started_at >= start,
            ExecutionTrace.started_at < end,
        )
    ).scalar_one()
    return Decimal(str(total)), None


def evaluate_error_rate(
    db: Session,
    organization_id: uuid.UUID,
    rule: AlertRule,
    now: datetime,
) -> tuple[Decimal | None, str | None]:
    """Compute failed/total ratio over the rule window, honoring min_sample_size."""
    start, end = compute_window_bounds(now, rule.window_mode, rule.window_minutes)
    total: int = db.execute(
        select(func.count(AgentRun.id)).where(
            AgentRun.organization_id == organization_id,
            AgentRun.created_at >= start,
            AgentRun.created_at < end,
        )
    ).scalar_one()
    if total < rule.min_sample_size:
        return None, "insufficient_sample"
    failed: int = db.execute(
        select(func.count(AgentRun.id)).where(
            AgentRun.organization_id == organization_id,
            AgentRun.status == "failed",
            AgentRun.created_at >= start,
            AgentRun.created_at < end,
        )
    ).scalar_one()
    return (Decimal(failed) / Decimal(total)).quantize(Decimal("0.000001")), None


def evaluate_eval_score_drop(
    db: Session,
    organization_id: uuid.UUID,
    rule: AlertRule,
    now: datetime,
) -> tuple[Decimal | None, str | None]:
    """Compare mean non-null EvaluationResult.score in current vs preceding UTC window."""
    start, end = compute_window_bounds(now, rule.window_mode, rule.window_minutes)
    span = end - start
    prev_start = start - span

    cur_count, cur_avg = db.execute(
        select(func.count(EvaluationResult.id), func.avg(EvaluationResult.score))
        .join(EvaluationRun, EvaluationResult.evaluation_run_id == EvaluationRun.id)
        .where(
            EvaluationRun.organization_id == organization_id,
            EvaluationResult.score.is_not(None),
            EvaluationResult.created_at >= start,
            EvaluationResult.created_at < end,
        )
    ).one()
    prev_count, prev_avg = db.execute(
        select(func.count(EvaluationResult.id), func.avg(EvaluationResult.score))
        .join(EvaluationRun, EvaluationResult.evaluation_run_id == EvaluationRun.id)
        .where(
            EvaluationRun.organization_id == organization_id,
            EvaluationResult.score.is_not(None),
            EvaluationResult.created_at >= prev_start,
            EvaluationResult.created_at < start,
        )
    ).one()
    if int(str(cur_count)) < rule.min_sample_size or int(str(prev_count)) < rule.min_sample_size:
        return None, "insufficient_sample"
    drop = Decimal(str(prev_avg)) - Decimal(str(cur_avg))
    return drop.quantize(Decimal("0.000001")), None


def evaluate_worker_stale(
    db: Session,
    now: datetime,
    stale_after_seconds: int = 45,
) -> tuple[Decimal | None, str | None]:
    """Count stale workers based on WorkerHeartbeat.last_heartbeat_at."""
    cutoff = now - timedelta(seconds=stale_after_seconds)
    stale_count: int = db.execute(
        select(func.count(WorkerHeartbeat.worker_id)).where(
            WorkerHeartbeat.last_heartbeat_at < cutoff
        )
    ).scalar_one()
    return Decimal(stale_count), None


def _compute_observed(
    db: Session, organization_id: uuid.UUID, rule: AlertRule, now: datetime
) -> tuple[Decimal | None, str | None]:
    if rule.metric_type == "cost_budget_usd":
        return evaluate_cost_budget(db, organization_id, rule, now)
    if rule.metric_type == "error_rate":
        return evaluate_error_rate(db, organization_id, rule, now)
    if rule.metric_type == "eval_score_drop":
        return evaluate_eval_score_drop(db, organization_id, rule, now)
    if rule.metric_type == "worker_stale":
        return evaluate_worker_stale(db, now)
    return None, "unsupported_metric"


def evaluate_rule_and_persist_outbox(
    db: Session,
    organization_id: uuid.UUID,
    rule_id: uuid.UUID,
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> EvaluationResultSummary:
    """Evaluate one tenant-scoped rule and atomically persist event + outbox delivery."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    rule = db.execute(
        select(AlertRule).where(
            AlertRule.id == rule_id,
            AlertRule.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if rule is None or not rule.is_active:
        return EvaluationResultSummary(
            rule_id=rule_id,
            status="skipped",
            observed_value=None,
            reason="rule_inactive_or_missing",
        )

    observed, skip_reason = _compute_observed(db, organization_id, rule, current)
    rule.next_eval_at = current + timedelta(seconds=rule.evaluation_interval_seconds)

    if observed is None:
        if commit:
            db.commit()
        return EvaluationResultSummary(
            rule_id=rule.id, status="skipped", observed_value=None, reason=skip_reason
        )

    dedup_key = f"{rule.id}:{rule.metric_type}:{rule.currency or 'global'}"
    active_event = db.execute(
        select(AlertEvent).where(
            AlertEvent.organization_id == organization_id,
            AlertEvent.dedup_key == dedup_key,
            AlertEvent.status == "firing",
        )
    ).scalar_one_or_none()

    breached = observed >= rule.threshold
    event_id: uuid.UUID | None = None
    delivery_id: uuid.UUID | None = None
    status = "resolved"

    if breached:
        status = "firing"
        if active_event is None:
            event = AlertEvent(
                organization_id=organization_id,
                rule_id=rule.id,
                dedup_key=dedup_key,
                status="firing",
                observed_value=observed,
                threshold=rule.threshold,
                currency=rule.currency,
                triggered_at=current,
                last_delivery_enqueued_at=current if rule.webhook_url else None,
            )
            db.add(event)
            db.flush()
            event_id = event.id
            if rule.webhook_url:
                delivery = WebhookDelivery(
                    organization_id=organization_id,
                    event_id=event.id,
                    notification_kind="initial",
                    idempotency_key=f"{event.id}:initial",
                    status="pending",
                    next_attempt_at=current,
                    created_at=current,
                )
                db.add(delivery)
                db.flush()
                delivery_id = delivery.id
        else:
            event_id = active_event.id
            active_event.observed_value = observed
            cooldown = timedelta(minutes=rule.cooldown_minutes)
            last_sent = active_event.last_delivery_succeeded_at
            last_enq = active_event.last_delivery_enqueued_at
            ref_time = last_sent if last_sent is not None else last_enq
            if ref_time is not None and ref_time.tzinfo is None:
                ref_time = ref_time.replace(tzinfo=UTC)
            if rule.webhook_url and (ref_time is None or current >= ref_time + cooldown):
                bucket = int(current.timestamp() // max(rule.cooldown_minutes * 60, 60))
                idem_key = f"{active_event.id}:reminder:{bucket}"
                exists = db.execute(
                    select(WebhookDelivery.id).where(WebhookDelivery.idempotency_key == idem_key)
                ).scalar_one_or_none()
                if exists is None:
                    active_event.last_delivery_enqueued_at = current
                    delivery = WebhookDelivery(
                        organization_id=organization_id,
                        event_id=active_event.id,
                        notification_kind="reminder",
                        idempotency_key=idem_key,
                        status="pending",
                        next_attempt_at=current,
                        created_at=current,
                    )
                    db.add(delivery)
                    db.flush()
                    delivery_id = delivery.id
    elif active_event is not None:
        active_event.status = "resolved"
        active_event.resolved_at = current
        active_event.observed_value = observed
        event_id = active_event.id
        if rule.webhook_url:
            active_event.last_delivery_enqueued_at = current
            delivery = WebhookDelivery(
                organization_id=organization_id,
                event_id=active_event.id,
                notification_kind="resolved",
                idempotency_key=f"{active_event.id}:resolved",
                status="pending",
                next_attempt_at=current,
                created_at=current,
            )
            db.add(delivery)
            db.flush()
            delivery_id = delivery.id

    if commit:
        db.commit()
    return EvaluationResultSummary(
        rule_id=rule.id,
        status=status,
        observed_value=observed,
        event_id=event_id,
        delivery_id=delivery_id,
    )


def dispatch_webhook_delivery(
    db: Session,
    organization_id: uuid.UUID,
    delivery_id: uuid.UUID,
    *,
    current_key_b64: str | None = None,
    current_key_id: str = "v1",
    previous_key_b64: str | None = None,
    previous_key_id: str | None = None,
    now: datetime | None = None,
    sender: Callable[[str, bytes, dict[str, str]], WebhookHttpResult] | None = None,
    commit: bool = True,
) -> str:
    """Attempt one outbound delivery for a WebhookDelivery outbox row and record attempt."""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    delivery = db.execute(
        select(WebhookDelivery).where(
            WebhookDelivery.id == delivery_id,
            WebhookDelivery.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if delivery is None or delivery.status in ("delivered", "dead_letter"):
        return "skipped"

    event = db.execute(
        select(AlertEvent).where(
            AlertEvent.id == delivery.event_id,
            AlertEvent.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if event is None or event.rule_id is None:
        delivery.status = "dead_letter"
        if commit:
            db.commit()
        return "dead_letter"

    rule = db.execute(
        select(AlertRule).where(
            AlertRule.id == event.rule_id,
            AlertRule.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if rule is None or not rule.webhook_url:
        delivery.status = "dead_letter"
        if commit:
            db.commit()
        return "dead_letter"

    payload = {
        "delivery_id": delivery.idempotency_key,
        "event_id": str(event.id),
        "rule_id": str(rule.id),
        "rule_name": rule.name,
        "notification_kind": delivery.notification_kind,
        "status": event.status,
        "metric_type": rule.metric_type,
        "observed_value": str(event.observed_value),
        "threshold": str(event.threshold),
        "currency": event.currency,
        "triggered_at": event.triggered_at.isoformat(),
    }
    raw_body = json.dumps(payload, sort_keys=True).encode("utf-8")
    headers = {"X-AEGIS-Delivery-Id": delivery.idempotency_key}

    if rule.webhook_secret_ciphertext and rule.webhook_secret_key_id and current_key_b64:
        secret = decrypt_webhook_secret(
            rule.webhook_secret_ciphertext,
            key_id=rule.webhook_secret_key_id,
            current_key_b64=current_key_b64,
            current_key_id=current_key_id,
            previous_key_b64=previous_key_b64,
            previous_key_id=previous_key_id,
        )
        headers["X-AEGIS-Signature-256"] = compute_webhook_signature(
            secret, int(time.time()), raw_body
        )

    attempt_number = delivery.attempt_count + 1
    resolved_sender = sender if sender is not None else send_webhook_post
    result = resolved_sender(rule.webhook_url, raw_body, headers)
    delivery.attempt_count = attempt_number

    db.add(
        WebhookDeliveryAttempt(
            organization_id=organization_id,
            delivery_id=delivery.id,
            attempt_number=attempt_number,
            http_status=result.http_status,
            error_code=result.error_code,
            error_message=result.error_message,
            duration_ms=result.duration_ms,
            attempted_at=current,
        )
    )

    if result.error_code is None:
        delivery.status = "delivered"
        delivery.delivered_at = current
        event.last_delivery_succeeded_at = current
    elif not result.retryable or attempt_number >= MAX_WEBHOOK_ATTEMPTS:
        delivery.status = "dead_letter"
    else:
        backoff = _RETRY_BACKOFF_SECONDS[min(attempt_number - 1, len(_RETRY_BACKOFF_SECONDS) - 1)]
        delivery.status = "retrying"
        delivery.next_attempt_at = current + timedelta(seconds=backoff)

    if commit:
        db.commit()
    return delivery.status
