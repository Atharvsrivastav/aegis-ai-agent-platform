"""Tests for PostgreSQL-backed console session revocation and login rate limiting."""

import hashlib
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient


def test_console_auth_endpoints_require_api_key(client: TestClient) -> None:
    """All /api/v1/console-auth endpoints must reject unauthenticated callers."""
    unauth = TestClient(client.app)
    h = hashlib.sha256(b"test-session").hexdigest()
    assert (
        unauth.post(
            "/api/v1/console-auth/login-attempt",
            json={"client_hash": h, "succeeded": False},
        ).status_code
        == 401
    )
    assert (
        unauth.post(
            "/api/v1/console-auth/sessions/verify",
            json={"session_id_hash": h},
        ).status_code
        == 401
    )


def test_console_login_rate_limiting_and_reset(client: TestClient) -> None:
    """Exceeding console_login_max_attempts blocks further attempts until reset."""
    ch = hashlib.sha256(b"192.0.2.10").hexdigest()
    for _ in range(5):
        res = client.post(
            "/api/v1/console-auth/login-attempt",
            json={"client_hash": ch, "succeeded": False},
        )
        assert res.status_code == 200
        assert res.json()["allowed"] is True

    # 6th attempt must be blocked
    blocked = client.post(
        "/api/v1/console-auth/login-attempt",
        json={"client_hash": ch, "succeeded": False},
    )
    assert blocked.status_code == 200
    assert blocked.json()["allowed"] is False
    assert blocked.json()["retry_after_seconds"] >= 1

    # Successful login clears the rate-limit record
    ok = client.post(
        "/api/v1/console-auth/login-attempt",
        json={"client_hash": ch, "succeeded": True},
    )
    assert ok.status_code == 200
    assert ok.json()["allowed"] is True


def test_console_session_create_verify_and_revoke(client: TestClient) -> None:
    """Server-side session revocation immediately invalidates the session hash."""
    sh = hashlib.sha256(b"random-jti-value").hexdigest()
    exp = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

    created = client.post(
        "/api/v1/console-auth/sessions",
        json={"session_id_hash": sh, "expires_at": exp},
    )
    assert created.status_code == 201
    assert created.json()["active"] is True

    v1 = client.post(
        "/api/v1/console-auth/sessions/verify",
        json={"session_id_hash": sh},
    )
    assert v1.status_code == 200
    assert v1.json()["active"] is True

    rev = client.post(
        "/api/v1/console-auth/sessions/revoke",
        json={"session_id_hash": sh},
    )
    assert rev.status_code == 200
    assert rev.json()["active"] is False

    v2 = client.post(
        "/api/v1/console-auth/sessions/verify",
        json={"session_id_hash": sh},
    )
    assert v2.status_code == 200
    assert v2.json()["active"] is False
