"""Tests for M8.1 API rate limiting (AEGIS-SEC-02) and SecurityAuditLog (AEGIS-SEC-03)."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.models.audit_log import AuditLogImmutableError, SecurityAuditLog
from app.services.audit_service import (
    list_security_audit_logs,
    record_security_audit_event,
    sanitize_audit_metadata,
)
from app.services.rate_limit_service import (
    RateLimitStorageError,
    enforce_api_rate_limit,
)

_API_KEY = "test-m8-1-api-key"


def _make_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "environment": "test",
        "database_url": "sqlite+pysqlite:///:memory:",
        "api_key": _API_KEY,
        "rate_limit_agent_runs_max": 2,
        "rate_limit_agent_runs_window_seconds": 60,
        "rate_limit_evaluation_runs_max": 2,
        "rate_limit_evaluation_runs_window_seconds": 60,
        "rate_limit_jobs_max": 2,
        "rate_limit_jobs_window_seconds": 60,
        "rate_limit_change_password_max": 2,
        "rate_limit_change_password_window_seconds": 120,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _register_and_login(
    client: TestClient,
    *,
    email: str,
    org_name: str,
    password: str = "StrongPass!1234",
) -> tuple[dict[str, str], dict[str, object]]:
    headers = {"X-API-Key": _API_KEY}
    reg = client.post(
        "/api/v1/auth/register",
        headers=headers,
        json={
            "email": email,
            "password": password,
            "full_name": "Test Operator",
            "organization_name": org_name,
        },
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        headers=headers,
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    data = login.json()
    auth_headers = {"X-API-Key": _API_KEY, "X-Session-Token": data["session_token"]}
    return auth_headers, data


def _build_sqlite_db(
    tmp_path: Path, **overrides: object
) -> tuple[Settings, object, sessionmaker[Session]]:
    db_path = tmp_path / "m8_1_test.db"
    settings = _make_settings(database_url=f"sqlite+pysqlite:///{db_path}", **overrides)
    engine = create_db_engine(settings)
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    return settings, engine, session_factory


def test_rate_limit_enforces_429_and_retry_after_on_protected_endpoints(
    tmp_path: Path,
) -> None:
    settings, engine, session_factory = _build_sqlite_db(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.engine = engine
        app.state.session_factory = session_factory

        auth_a, _ = _register_and_login(client, email="rla@example.com", org_name="Org RL A")
        auth_b, _ = _register_and_login(client, email="rlb@example.com", org_name="Org RL B")

        agent_res = client.post(
            "/api/v1/agents",
            headers=auth_a,
            json={
                "name": "rl-agent",
                "model_provider": "test",
                "model_name": "test-model",
                "system_prompt": "Be concise.",
            },
        )
        assert agent_res.status_code == 201
        agent_id = agent_res.json()["id"]

        # 2 allowed, 3rd returns 429 with Retry-After
        for _ in range(2):
            r = client.post(
                "/api/v1/agents/runs",
                headers=auth_a,
                json={"agent_id": agent_id, "input": {"prompt": "hello"}},
            )
            assert r.status_code == 201
        r3 = client.post(
            "/api/v1/agents/runs",
            headers=auth_a,
            json={"agent_id": agent_id, "input": {"prompt": "hello"}},
        )
        assert r3.status_code == 429
        assert int(r3.headers["Retry-After"]) >= 1

        # Independent quota for Org B
        agent_b = client.post(
            "/api/v1/agents",
            headers=auth_b,
            json={
                "name": "rl-agent-b",
                "model_provider": "test",
                "model_name": "test-model",
                "system_prompt": "Be concise.",
            },
        )
        assert agent_b.status_code == 201
        rb = client.post(
            "/api/v1/agents/runs",
            headers=auth_b,
            json={"agent_id": agent_b.json()["id"], "input": {"prompt": "hi"}},
        )
        assert rb.status_code == 201

        # Jobs endpoint rate limit
        for idx in range(2):
            jr = client.post(
                "/api/v1/jobs",
                headers=auth_a,
                json={
                    "job_type": "agent_execution",
                    "idempotency_key": f"rl-job-{idx}",
                    "payload": {"agent_id": agent_id, "prompt": "hi"},
                },
            )
            assert jr.status_code == 202
        jr3 = client.post(
            "/api/v1/jobs",
            headers=auth_a,
            json={
                "job_type": "agent_execution",
                "idempotency_key": "rl-job-2",
                "payload": {"agent_id": agent_id, "prompt": "hi"},
            },
        )
        assert jr3.status_code == 429
        assert int(jr3.headers["Retry-After"]) >= 1

        # Change-password endpoint rate limit
        for _ in range(2):
            cp = client.post(
                "/api/v1/auth/change-password",
                headers=auth_a,
                json={"current_password": "wrong", "new_password": "NewStrongPass!999"},
            )
            assert cp.status_code == 401
        cp3 = client.post(
            "/api/v1/auth/change-password",
            headers=auth_a,
            json={"current_password": "wrong", "new_password": "NewStrongPass!999"},
        )
        assert cp3.status_code == 429
        assert int(cp3.headers["Retry-After"]) >= 1


def test_rate_limit_window_expiration_and_fail_closed_storage_error(
    tmp_path: Path,
) -> None:
    settings, _, session_factory = _build_sqlite_db(
        tmp_path, rate_limit_jobs_max=1, rate_limit_jobs_window_seconds=30
    )
    org_id = uuid.uuid4()
    user_id = uuid.uuid4()
    t0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)

    with session_factory() as db:
        enforce_api_rate_limit(
            db,
            settings,
            endpoint_group="jobs",
            organization_id=org_id,
            user_id=user_id,
            now=t0,
        )
        with pytest.raises(Exception) as exc_info:
            enforce_api_rate_limit(
                db,
                settings,
                endpoint_group="jobs",
                organization_id=org_id,
                user_id=user_id,
                now=t0 + timedelta(seconds=10),
            )
        assert getattr(exc_info.value, "retry_after_seconds", None) == 20

        # Window expired -> succeeds again
        enforce_api_rate_limit(
            db,
            settings,
            endpoint_group="jobs",
            organization_id=org_id,
            user_id=user_id,
            now=t0 + timedelta(seconds=31),
        )

        # Missing identity fails closed
        with pytest.raises(RateLimitStorageError):
            enforce_api_rate_limit(
                db,
                settings,
                endpoint_group="jobs",
                organization_id=None,
                user_id=None,
            )

        # Storage failure (DB error, timeout, unexpected error) fails closed without leaking details
        for err in (
            OperationalError("stmt", {}, Exception("sensitive-db-host:5432")),
            TimeoutError("pg socket timeout"),
            RuntimeError("unexpected driver failure"),
        ):
            with patch(
                "app.services.rate_limit_service._increment_bucket_generic",
                side_effect=err,
            ), pytest.raises(RateLimitStorageError) as storage_exc:
                enforce_api_rate_limit(
                    db,
                    settings,
                    endpoint_group="jobs",
                    organization_id=org_id,
                    user_id=user_id,
                    now=t0 + timedelta(seconds=40),
                )
            assert "sensitive-db-host" not in str(storage_exc.value)
            assert "pg socket timeout" not in str(storage_exc.value)

        # Rate-limit check must NOT commit unrelated pending changes on caller's Session
        from app.models.identity import Organization

        uncommitted_org = Organization(
            name="Uncommitted Org",
            slug=f"uncommitted-{uuid.uuid4().hex[:8]}",
            status="active",
        )
        db.add(uncommitted_org)
        enforce_api_rate_limit(
            db,
            settings,
            endpoint_group="jobs",
            organization_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            now=t0 + timedelta(seconds=40),
        )
        assert uncommitted_org in db.new
        db.rollback()
        assert db.scalar(select(Organization).where(Organization.id == uncommitted_org.id)) is None


def test_security_audit_logs_events_isolation_immutability_and_redaction(
    tmp_path: Path,
) -> None:
    settings, engine, session_factory = _build_sqlite_db(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.engine = engine
        app.state.session_factory = session_factory

        auth_a, data_a = _register_and_login(
            client, email="owner-a@example.com", org_name="Audit Org A"
        )
        auth_b, data_b = _register_and_login(
            client, email="owner-b@example.com", org_name="Audit Org B"
        )
        # Register a third user so Org A can add them as a viewer
        _, _ = _register_and_login(
            client, email="viewer-a@example.com", org_name="Viewer Personal"
        )

        # Failed login and unknown email must NEVER enter security_audit_logs
        bad_login = client.post(
            "/api/v1/auth/login",
            headers={"X-API-Key": _API_KEY},
            json={"email": "unknown-user@example.com", "password": "WrongPassword!123"},
        )
        assert bad_login.status_code == 401
        bad_pw = client.post(
            "/api/v1/auth/login",
            headers={"X-API-Key": _API_KEY},
            json={"email": "owner-a@example.com", "password": "WrongPassword!123"},
        )
        assert bad_pw.status_code == 401

        # Add viewer-a to Org A
        add_res = client.post(
            "/api/v1/organizations/current/members",
            headers=auth_a,
            json={"email": "viewer-a@example.com", "role": "viewer"},
        )
        assert add_res.status_code == 201
        viewer_login = client.post(
            "/api/v1/auth/login",
            headers={"X-API-Key": _API_KEY},
            json={"email": "viewer-a@example.com", "password": "StrongPass!1234"},
        )
        assert viewer_login.status_code == 200
        viewer_headers = {
            "X-API-Key": _API_KEY,
            "X-Session-Token": viewer_login.json()["session_token"],
        }
        sw = client.post(
            "/api/v1/auth/switch-organization",
            headers=viewer_headers,
            json={"organization_id": data_a["active_organization_id"]},
        )
        assert sw.status_code == 200

        # Viewer cannot query audit logs
        denied = client.get("/api/v1/organizations/current/audit-logs", headers=viewer_headers)
        assert denied.status_code == 403

        # Org A Owner sees Org A events only, never Org B's
        logs_a = client.get("/api/v1/organizations/current/audit-logs", headers=auth_a)
        assert logs_a.status_code == 200
        body_a = logs_a.json()
        event_types_a = {item["event_type"] for item in body_a["items"]}
        assert "auth.register.succeeded" in event_types_a
        assert "auth.login.succeeded" in event_types_a
        assert "membership.added" in event_types_a
        assert "auth.organization.switched" in event_types_a
        assert all(
            item["organization_id"] == data_a["active_organization_id"]
            for item in body_a["items"]
        )

        logs_b = client.get("/api/v1/organizations/current/audit-logs", headers=auth_b)
        assert logs_b.status_code == 200
        assert all(
            item["organization_id"] == data_b["active_organization_id"]
            for item in logs_b.json()["items"]
        )

    # Verify metadata sanitization, immutability, and rollback behavior
    cleaned = sanitize_audit_metadata(
        {
            "role": "owner",
            "password": "leaked",
            "raw_prompt": "secret",
            "reason": "sk-proj-1234567890abcdef",
        }
    )
    assert cleaned == {"role": "owner", "reason": "[REDACTED]"}

    with session_factory() as db:
        first_log = db.scalar(select(SecurityAuditLog).limit(1))
        assert first_log is not None
        first_log.event_type = "tampered"
        with pytest.raises(AuditLogImmutableError):
            db.flush()
        db.rollback()

        first_log = db.scalar(select(SecurityAuditLog).limit(1))
        assert first_log is not None
        db.delete(first_log)
        with pytest.raises(AuditLogImmutableError):
            db.flush()
        db.rollback()

        # Bulk Core SQL UPDATE / DELETE via Session must also be blocked
        with pytest.raises(AuditLogImmutableError):
            db.execute(
                update(SecurityAuditLog)
                .where(SecurityAuditLog.id == first_log.id)
                .values(event_type="bulk_tampered")
            )
        db.rollback()

        with pytest.raises(AuditLogImmutableError):
            db.execute(delete(SecurityAuditLog).where(SecurityAuditLog.id == first_log.id))
        db.rollback()

        # Uncommitted audit event disappears on rollback
        org_tmp = uuid.UUID(str(data_a["active_organization_id"]))
        _, before_total = list_security_audit_logs(db, organization_id=org_tmp)
        record_security_audit_event(
            db,
            organization_id=org_tmp,
            event_type="rollback.test",
            commit=False,
        )
        db.rollback()
        _, after_total = list_security_audit_logs(db, organization_id=org_tmp)
        assert after_total == before_total

        # Missing security_audit_logs table must fail visibly (no silent suppression)
        db.execute(text("DROP TABLE security_audit_logs"))
        db.commit()
        with pytest.raises(OperationalError):
            record_security_audit_event(
                db,
                organization_id=uuid.UUID(str(data_a["active_organization_id"])),
                event_type="should.fail",
                commit=True,
            )
        db.rollback()

        # If rate-limit audit write fails after 429, enforce_route_rate_limit still blocks with 429
        from fastapi import HTTPException

        from app.api.rate_limit import enforce_route_rate_limit

        rl_settings = _make_settings(rate_limit_jobs_max=1, rate_limit_jobs_window_seconds=60)
        rl_org = uuid.uuid4()
        rl_user = uuid.uuid4()
        enforce_route_rate_limit(
            db,
            rl_settings,
            endpoint_group="jobs",
            organization_id=rl_org,
            user_id=rl_user,
        )
        with (
            patch(
                "app.api.rate_limit._record_rate_limit_audit_isolated",
                side_effect=OperationalError("stmt", {}, Exception("audit db error")),
            ),
            pytest.raises(HTTPException) as http_exc,
        ):
            enforce_route_rate_limit(
                db,
                rl_settings,
                endpoint_group="jobs",
                organization_id=rl_org,
                user_id=rl_user,
            )
        assert http_exc.value.status_code == 429
        assert http_exc.value.headers is not None
        assert int(http_exc.value.headers["Retry-After"]) >= 1
        assert "audit db error" not in str(http_exc.value.detail)
