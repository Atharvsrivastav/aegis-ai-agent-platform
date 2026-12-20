"""Tests for the M9.6 control-plane periodic scheduler runner."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.models.alerting import AlertEvent, AlertRule, WebhookDelivery
from app.models.identity import Organization
from app.orchestration.models import ExecutionJob
from app.orchestration.scheduler_runner import (
    ControlPlaneScheduler,
    run_scheduler_cycle,
    verify_scheduler_db_role_least_privilege,
)


def _sqlite_session_factory() -> sessionmaker[Session]:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn: Any, _rec: Any) -> None:
        c = dbapi_conn.cursor()
        c.execute("PRAGMA foreign_keys=ON")
        c.close()

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_run_scheduler_cycle_enqueues_all_three_job_types_idempotently() -> None:
    factory = _sqlite_session_factory()
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)

    with factory() as db:
        active_org = Organization(
            id=uuid.uuid4(), name="Active", slug="active-org", status="active", is_legacy=False
        )
        legacy_org = Organization(
            id=uuid.uuid4(), name="Legacy", slug="legacy-org", status="active", is_legacy=True
        )
        db.add_all([active_org, legacy_org])
        db.flush()

        rule = AlertRule(
            organization_id=active_org.id,
            name="Stale Worker",
            metric_type="worker_stale",
            threshold=Decimal("1"),
            is_active=True,
            next_eval_at=now - timedelta(seconds=5),
        )
        ev = AlertEvent(
            organization_id=active_org.id,
            dedup_key="k1",
            status="firing",
            observed_value=Decimal("2"),
            threshold=Decimal("1"),
        )
        db.add_all([rule, ev])
        db.flush()

        delivery = WebhookDelivery(
            organization_id=active_org.id,
            event_id=ev.id,
            notification_kind="initial",
            idempotency_key="ev1:initial",
            status="pending",
            attempt_count=0,
            next_attempt_at=now - timedelta(seconds=5),
        )
        db.add(delivery)
        db.commit()

    first = run_scheduler_cycle(factory, now=now)
    assert first == {
        "alert_evaluations_enqueued": 1,
        "webhook_deliveries_enqueued": 1,
        "retention_cleanups_enqueued": 1,
    }

    # Immediate repeat sweep must enqueue zero duplicates
    second = run_scheduler_cycle(factory, now=now)
    assert second == {
        "alert_evaluations_enqueued": 0,
        "webhook_deliveries_enqueued": 0,
        "retention_cleanups_enqueued": 0,
    }

    with factory() as db:
        jobs = db.query(ExecutionJob).all()
        assert len(jobs) == 3
        assert {j.job_type for j in jobs} == {
            "alert_evaluation",
            "webhook_delivery",
            "retention_cleanup",
        }
        assert all(j.organization_id == active_org.id for j in jobs)


def test_control_plane_scheduler_graceful_shutdown() -> None:
    factory = _sqlite_session_factory()
    scheduler = ControlPlaneScheduler(factory, interval_seconds=1.0)
    scheduler.request_shutdown()
    scheduler.run_forever()


@pytest.mark.parametrize(
    ("role_row", "expected_error"),
    [
        (("aegis", True, False, False, False), "SUPERUSER"),
        (("aegis_admin", False, True, False, False), "BYPASSRLS"),
        (("aegis_creator", False, False, True, False), "CREATEROLE"),
        (("aegis_db", False, False, False, True), "CREATEDB"),
        (("aegis_scheduler", False, False, False, False), None),
    ],
)
def test_verify_scheduler_db_role_least_privilege(
    role_row: tuple[str, bool, bool, bool, bool],
    expected_error: str | None,
) -> None:
    settings = Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="production",
        debug=False,
        log_level="WARNING",
        database_url="postgresql+psycopg://aegis_scheduler:pw@localhost:5432/aegis",
        api_key=SecretStr("prod-test-key"),
    )
    mock_conn = MagicMock()
    mock_conn.execute.return_value.one_or_none.return_value = role_row
    mock_engine = MagicMock()
    mock_engine.dialect.name = "postgresql"
    mock_engine.connect.return_value.__enter__.return_value = mock_conn

    if expected_error is None:
        verify_scheduler_db_role_least_privilege(mock_engine, settings)
    else:
        with pytest.raises(RuntimeError, match=expected_error):
            verify_scheduler_db_role_least_privilege(mock_engine, settings)
