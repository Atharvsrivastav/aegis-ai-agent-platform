"""Unit tests for M9.5 idempotent periodic worker enqueue sweeps."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.alerting import AlertEvent, AlertRule, WebhookDelivery
from app.models.identity import Organization
from app.orchestration.models import ExecutionJob
from app.orchestration.scheduler import (
    enqueue_due_alert_evaluations,
    enqueue_due_retention_cleanup,
    enqueue_due_webhook_deliveries,
)


def _sqlite_engine() -> Any:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn: Any, _rec: Any) -> None:
        c = dbapi_conn.cursor()
        c.execute("PRAGMA foreign_keys=ON")
        c.close()

    Base.metadata.create_all(engine)
    return engine


def test_enqueue_due_alert_evaluations_idempotent_and_skips_inactive() -> None:
    engine = _sqlite_engine()
    now = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Acme", slug="acme", status="active")
        db.add(org)
        db.flush()

        due_rule = AlertRule(
            organization_id=org.id,
            name="Due",
            metric_type="worker_stale",
            threshold=Decimal("1"),
            evaluation_interval_seconds=300,
            is_active=True,
            next_eval_at=now - timedelta(seconds=10),
        )
        inactive_rule = AlertRule(
            organization_id=org.id,
            name="Inactive",
            metric_type="worker_stale",
            threshold=Decimal("1"),
            is_active=False,
            next_eval_at=now - timedelta(seconds=10),
        )
        future_rule = AlertRule(
            organization_id=org.id,
            name="Future",
            metric_type="worker_stale",
            threshold=Decimal("1"),
            is_active=True,
            next_eval_at=now + timedelta(minutes=10),
        )
        db.add_all([due_rule, inactive_rule, future_rule])
        db.commit()

        assert enqueue_due_alert_evaluations(db, now=now) == 1
        assert enqueue_due_alert_evaluations(db, now=now) == 0

        jobs = db.query(ExecutionJob).filter_by(job_type="alert_evaluation").all()
        assert len(jobs) == 1
        assert jobs[0].organization_id == org.id
        assert jobs[0].payload["rule_id"] == str(due_rule.id)


def test_enqueue_due_webhook_deliveries_and_retention_idempotency() -> None:
    engine = _sqlite_engine()
    now = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Beta", slug="beta", status="active")
        db.add(org)
        db.flush()
        ev = AlertEvent(
            organization_id=org.id,
            dedup_key="k1",
            status="firing",
            observed_value=Decimal("2"),
            threshold=Decimal("1"),
        )
        db.add(ev)
        db.flush()

        pending = WebhookDelivery(
            organization_id=org.id,
            event_id=ev.id,
            notification_kind="initial",
            idempotency_key="ev:initial",
            status="pending",
            attempt_count=0,
            next_attempt_at=now - timedelta(seconds=5),
        )
        done = WebhookDelivery(
            organization_id=org.id,
            event_id=ev.id,
            notification_kind="resolved",
            idempotency_key="ev:resolved",
            status="delivered",
            attempt_count=1,
            next_attempt_at=now - timedelta(seconds=5),
        )
        db.add_all([pending, done])
        db.commit()

        assert enqueue_due_webhook_deliveries(db, now=now) == 1
        assert enqueue_due_webhook_deliveries(db, now=now) == 0

        assert enqueue_due_retention_cleanup(db, organization_id=org.id, now=now) is True
        assert enqueue_due_retention_cleanup(db, organization_id=org.id, now=now) is False
        assert (
            enqueue_due_retention_cleanup(
                db, organization_id=org.id, now=now + timedelta(days=1)
            )
            is True
        )
