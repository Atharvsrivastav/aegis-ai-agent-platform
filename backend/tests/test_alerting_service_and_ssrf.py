"""Unit tests for M9.2 SSRF protection, metric evaluation, lifecycle, and outbox delivery."""

from __future__ import annotations

import base64
import os
import socket
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.core.webhook_crypto import encrypt_webhook_secret
from app.db.base import Base
from app.models.agent import AgentDefinition, AgentRun
from app.models.alerting import (
    AlertEvent,
    AlertRule,
    WebhookDelivery,
    WebhookDeliveryAttempt,
)
from app.models.identity import Organization
from app.models.observability import ExecutionTrace
from app.services.alerting_service import (
    MAX_WEBHOOK_ATTEMPTS,
    compute_window_bounds,
    dispatch_webhook_delivery,
    evaluate_rule_and_persist_outbox,
)
from app.services.webhook_ssrf import (
    WebhookHttpResult,
    WebhookSSRFError,
    resolve_and_validate_webhook_target,
    send_webhook_post,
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


def _fake_resolver(ips: list[str]) -> Any:
    def _resolve(_host: str, port: int, type: int = 0) -> list[Any]:
        return [(socket.AF_INET, type, 0, "", (ip, port)) for ip in ips]

    return _resolve


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://example.com:8443/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/hook",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
    ],
)
def test_ssrf_blocks_unsafe_urls_and_ips(bad_url: str) -> None:
    with pytest.raises(WebhookSSRFError):
        resolve_and_validate_webhook_target(bad_url, resolver=_fake_resolver(["93.184.216.34"]))


def test_ssrf_blocks_dns_rebinding_to_private_ip() -> None:
    res = send_webhook_post(
        "https://hooks.example.com/alert",
        b"{}",
        {},
        resolver=_fake_resolver(["93.184.216.34", "169.254.169.254"]),
    )
    assert res.error_code == "ssrf_blocked"
    assert res.retryable is False


def test_utc_calendar_day_window_rollover() -> None:
    before_midnight = datetime(2026, 12, 19, 23, 59, 59, tzinfo=UTC)
    s1, e1 = compute_window_bounds(before_midnight, "utc_calendar_day", 60)
    assert s1 == datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC)
    assert e1 == before_midnight

    midnight = datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC)
    s2, e2 = compute_window_bounds(midnight, "utc_calendar_day", 60)
    assert s2 == midnight
    assert e2 == midnight


def test_cost_budget_currency_isolation_and_alert_lifecycle() -> None:
    engine = _sqlite_engine()
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Acme", slug="acme")
        db.add(org)
        db.flush()

        agent = AgentDefinition(
            id=uuid.uuid4(),
            organization_id=org.id,
            name="bot",
            model_provider="test",
            model_name="test",
            system_prompt="hi",
        )
        db.add(agent)
        db.flush()

        r_usd = AgentRun(
            id=uuid.uuid4(),
            organization_id=org.id,
            agent_id=agent.id,
            status="completed",
            input={"prompt": "a"},
            created_at=now - timedelta(minutes=5),
        )
        r_eur = AgentRun(
            id=uuid.uuid4(),
            organization_id=org.id,
            agent_id=agent.id,
            status="completed",
            input={"prompt": "b"},
            created_at=now - timedelta(minutes=5),
        )
        db.add_all([r_usd, r_eur])
        db.flush()

        # USD trace = 12, EUR trace = 999 (must NOT be summed into USD rule)
        db.add_all(
            [
                ExecutionTrace(
                    id=uuid.uuid4(),
                    organization_id=org.id,
                    run_id=r_usd.id,
                    agent_id=agent.id,
                    trace_id=f"tr-{uuid.uuid4().hex[:16]}",
                    provider="test",
                    model="test",
                    status="completed",
                    started_at=now - timedelta(minutes=5),
                    total_estimated_cost=Decimal("12.00"),
                    currency="USD",
                ),
                ExecutionTrace(
                    id=uuid.uuid4(),
                    organization_id=org.id,
                    run_id=r_eur.id,
                    agent_id=agent.id,
                    trace_id=f"tr-{uuid.uuid4().hex[:16]}",
                    provider="test",
                    model="test",
                    status="completed",
                    started_at=now - timedelta(minutes=5),
                    total_estimated_cost=Decimal("999.00"),
                    currency="EUR",
                ),
            ]
        )
        rule = AlertRule(
            organization_id=org.id,
            name="USD Cap",
            metric_type="cost_budget_usd",
            threshold=Decimal("10.00"),
            currency="USD",
            window_mode="rolling",
            window_minutes=60,
            cooldown_minutes=60,
            webhook_url="https://hooks.example.com/aegis",
        )
        db.add(rule)
        db.commit()

        # First eval fires event + creates initial outbox delivery
        r1 = evaluate_rule_and_persist_outbox(db, org.id, rule.id, now=now)
        assert r1.status == "firing"
        assert r1.observed_value == Decimal("12.00")
        assert r1.event_id is not None
        assert r1.delivery_id is not None

        # Second eval within cooldown reuses event & suppresses duplicate delivery
        r2 = evaluate_rule_and_persist_outbox(db, org.id, rule.id, now=now + timedelta(minutes=5))
        assert r2.status == "firing"
        assert r2.event_id == r1.event_id
        assert r2.delivery_id is None

        # Later eval after window passes resolves event + enqueues resolved delivery
        r3 = evaluate_rule_and_persist_outbox(
            db, org.id, rule.id, now=now + timedelta(minutes=120)
        )
        assert r3.status == "resolved"
        assert r3.event_id == r1.event_id
        assert r3.delivery_id is not None


def test_webhook_delivery_retry_exhaustion_and_signing() -> None:
    engine = _sqlite_engine()
    key = base64.b64encode(os.urandom(32)).decode("ascii")
    enc = encrypt_webhook_secret("whsec_live", key_b64=key, key_id="v1")
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    seen_headers: list[dict[str, str]] = []

    def _transient_fail(_u: str, _b: bytes, h: dict[str, str]) -> WebhookHttpResult:
        seen_headers.append(h)
        return WebhookHttpResult(
            http_status=503,
            error_code="http_503",
            error_message="Service Unavailable",
            duration_ms=12,
            retryable=True,
        )

    with Session(engine) as db:
        org = Organization(id=uuid.uuid4(), name="Acme", slug="acme-2")
        db.add(org)
        db.flush()
        rule = AlertRule(
            organization_id=org.id,
            name="Budget",
            metric_type="worker_stale",
            threshold=Decimal("1"),
            webhook_url="https://hooks.example.com/aegis",
            webhook_secret_ciphertext=enc.ciphertext,
            webhook_secret_key_id=enc.key_id,
        )
        db.add(rule)
        db.flush()
        ev = AlertEvent(
            organization_id=org.id,
            rule_id=rule.id,
            dedup_key="k",
            status="firing",
            observed_value=Decimal("2"),
            threshold=Decimal("1"),
        )
        db.add(ev)
        db.flush()
        delivery = WebhookDelivery(
            organization_id=org.id,
            event_id=ev.id,
            notification_kind="initial",
            idempotency_key=f"{ev.id}:initial",
        )
        db.add(delivery)
        db.commit()

        for attempt in range(1, MAX_WEBHOOK_ATTEMPTS + 1):
            st = dispatch_webhook_delivery(
                db,
                org.id,
                delivery.id,
                current_key_b64=key,
                current_key_id="v1",
                now=now + timedelta(minutes=attempt),
                sender=_transient_fail,
            )
            if attempt < MAX_WEBHOOK_ATTEMPTS:
                assert st == "retrying"
            else:
                assert st == "dead_letter"

        assert all("X-AEGIS-Signature-256" in h for h in seen_headers)
        assert all(h["X-AEGIS-Delivery-Id"] == f"{ev.id}:initial" for h in seen_headers)
        attempts = db.query(WebhookDeliveryAttempt).filter_by(delivery_id=delivery.id).all()
        assert len(attempts) == MAX_WEBHOOK_ATTEMPTS
