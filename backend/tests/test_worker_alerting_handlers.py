"""End-to-end tests for M9.4 durable worker handlers (alerting, webhook, retention)."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch

from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.webhook_crypto import encrypt_webhook_secret
from app.db.base import Base
from app.models.agent import AgentDefinition, AgentRun
from app.models.alerting import AlertEvent, AlertRule, WebhookDelivery
from app.models.console_auth import ConsoleSession, LoginRateLimit
from app.models.identity import Organization
from app.models.observability import ExecutionTrace
from app.orchestration.handlers import (
    get_registered_handler,
    handle_alert_evaluation,
    handle_retention_cleanup,
    handle_webhook_delivery,
)
from app.orchestration.models import ExecutionJob
from app.services.webhook_ssrf import WebhookHttpResult


def _sqlite_engine() -> Any:
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn: Any, _rec: Any) -> None:
        c = dbapi_conn.cursor()
        c.execute("PRAGMA foreign_keys=ON")
        c.close()

    Base.metadata.create_all(engine)
    return engine


def _settings(key_b64: str) -> Settings:
    return Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="test",
        debug=False,
        log_level="WARNING",
        database_url="sqlite:///:memory:",
        api_key=SecretStr("worker-test-key"),
        webhook_encryption_key=SecretStr(key_b64),
        webhook_encryption_key_id="v1",
    )


def test_registered_handlers_include_m9_and_retention() -> None:
    assert get_registered_handler("alert_evaluation") is handle_alert_evaluation
    assert get_registered_handler("webhook_delivery") is handle_webhook_delivery
    assert get_registered_handler("retention_cleanup") is handle_retention_cleanup


def test_end_to_end_alert_eval_outbox_delivery_and_tenant_isolation() -> None:
    engine = _sqlite_engine()
    key_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    settings = _settings(key_b64)
    enc = encrypt_webhook_secret("whsec_e2e", key_b64=key_b64, key_id="v1")
    now = datetime.now(UTC)

    with Session(engine) as db:
        org_a = Organization(id=uuid.uuid4(), name="Org A", slug="org-a", status="active")
        org_b = Organization(id=uuid.uuid4(), name="Org B", slug="org-b", status="active")
        db.add_all([org_a, org_b])
        db.flush()

        agent = AgentDefinition(
            id=uuid.uuid4(),
            organization_id=org_a.id,
            name="agent",
            model_provider="test",
            model_name="test",
            system_prompt="hi",
        )
        db.add(agent)
        db.flush()
        run = AgentRun(
            id=uuid.uuid4(),
            organization_id=org_a.id,
            agent_id=agent.id,
            status="completed",
            input={"prompt": "test"},
            created_at=now - timedelta(minutes=2),
        )
        db.add(run)
        db.flush()
        db.add(
            ExecutionTrace(
                id=uuid.uuid4(),
                organization_id=org_a.id,
                run_id=run.id,
                agent_id=agent.id,
                trace_id=f"tr-{uuid.uuid4().hex[:12]}",
                provider="test",
                model="test",
                status="completed",
                started_at=now - timedelta(minutes=2),
                total_estimated_cost=Decimal("50.00"),
                currency="USD",
            )
        )
        rule = AlertRule(
            organization_id=org_a.id,
            name="Budget Cap",
            metric_type="cost_budget_usd",
            threshold=Decimal("10.00"),
            currency="USD",
            window_mode="rolling",
            window_minutes=60,
            webhook_url="https://hooks.example.com/aegis",
            webhook_secret_ciphertext=enc.ciphertext,
            webhook_secret_key_id=enc.key_id,
        )
        db.add(rule)
        db.commit()

        # Cross-tenant eval job for org_b pointing at org_a rule -> skipped (no event created)
        cross_job = ExecutionJob(
            id=uuid.uuid4(),
            organization_id=org_b.id,
            job_type="alert_evaluation",
            status="running",
            payload={"rule_id": str(rule.id)},
            idempotency_key="cross-eval",
        )
        cross_out = asyncio.run(handle_alert_evaluation(db, settings, cross_job))
        assert cross_out.succeeded is True
        assert cross_out.result_reference is not None
        assert cross_out.result_reference["status"] == "skipped"
        assert db.query(AlertEvent).count() == 0

        # Authorized org_a eval job -> creates firing event + pending outbox delivery
        eval_job = ExecutionJob(
            id=uuid.uuid4(),
            organization_id=org_a.id,
            job_type="alert_evaluation",
            status="running",
            payload={"rule_id": str(rule.id)},
            idempotency_key="org-a-eval",
        )
        eval_out = asyncio.run(handle_alert_evaluation(db, settings, eval_job))
        assert eval_out.succeeded is True
        assert eval_out.result_reference is not None
        assert eval_out.result_reference["status"] == "firing"
        delivery_id = eval_out.result_reference["delivery_id"]
        assert delivery_id is not None

        # Deliver webhook with mocked 200 OK
        del_job = ExecutionJob(
            id=uuid.uuid4(),
            organization_id=org_a.id,
            job_type="webhook_delivery",
            status="running",
            payload={"delivery_id": delivery_id},
            idempotency_key="org-a-del",
        )
        ok_resp = WebhookHttpResult(
            http_status=200,
            error_code=None,
            error_message=None,
            duration_ms=15,
            retryable=False,
        )
        with patch("app.services.alerting_service.send_webhook_post", return_value=ok_resp):
            del_out = asyncio.run(handle_webhook_delivery(db, settings, del_job))
        assert del_out.succeeded is True
        assert del_out.result_reference is not None
        assert del_out.result_reference["status"] == "delivered"

        refreshed = db.get(WebhookDelivery, uuid.UUID(delivery_id))
        assert refreshed is not None
        assert refreshed.status == "delivered"


def test_retention_cleanup_handler_purges_only_expired_rows() -> None:
    engine = _sqlite_engine()
    settings = _settings(base64.b64encode(os.urandom(32)).decode("ascii"))
    now = datetime.now(UTC)

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Ops", slug="ops", status="active")
        db.add(org)
        db.add_all(
            [
                ConsoleSession(
                    session_id_hash="expired-hash",
                    expires_at=now - timedelta(hours=2),
                ),
                ConsoleSession(
                    session_id_hash="active-hash",
                    expires_at=now + timedelta(hours=2),
                ),
                LoginRateLimit(
                    client_hash="old-ip",
                    window_started_at=now - timedelta(hours=48),
                    attempt_count=3,
                ),
            ]
        )
        db.commit()

        job = ExecutionJob(
            id=uuid.uuid4(),
            organization_id=org.id,
            job_type="retention_cleanup",
            status="running",
            payload={"rate_limit_retention_hours": 24},
            idempotency_key="ret-1",
        )
        out = asyncio.run(handle_retention_cleanup(db, settings, job))
        assert out.succeeded is True
        assert out.result_reference is not None
        assert out.result_reference["console_sessions_deleted"] == 1
        assert out.result_reference["login_rate_limits_deleted"] == 1
        assert db.query(ConsoleSession).count() == 1
