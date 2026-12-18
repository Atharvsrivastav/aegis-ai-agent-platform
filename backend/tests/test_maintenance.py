"""Tests for expired auth session and rate-limit retention cleanup (AEGIS-SEC-12)."""

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.models.console_auth import ConsoleSession, LoginRateLimit
from app.models.rate_limit import ApiRateLimit
from app.services.maintenance_service import purge_expired_auth_and_rate_limit_records


def test_purge_expired_auth_and_rate_limit_records(client: TestClient) -> None:
    """Only expired sessions and stale rate-limit rows are removed; active rows remain."""
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    session_factory = client.app.state.session_factory  # type: ignore[attr-defined]
    with session_factory() as db_session:
        db_session.add_all(
            [
                ConsoleSession(
                    session_id_hash="a" * 64,
                    expires_at=now - timedelta(minutes=1),
                ),
                ConsoleSession(
                    session_id_hash="b" * 64,
                    expires_at=now + timedelta(hours=1),
                ),
                LoginRateLimit(
                    client_hash="c" * 64,
                    attempt_count=3,
                    window_started_at=now - timedelta(hours=25),
                ),
                LoginRateLimit(
                    client_hash="d" * 64,
                    attempt_count=1,
                    window_started_at=now - timedelta(minutes=5),
                ),
                ApiRateLimit(
                    bucket_key="org:old:jobs",
                    endpoint_group="jobs",
                    attempt_count=10,
                    window_started_at=now - timedelta(hours=2),
                    window_expires_at=now - timedelta(minutes=1),
                ),
                ApiRateLimit(
                    bucket_key="org:new:jobs",
                    endpoint_group="jobs",
                    attempt_count=2,
                    window_started_at=now - timedelta(seconds=30),
                    window_expires_at=now + timedelta(seconds=30),
                ),
            ]
        )
        db_session.commit()

        counts = purge_expired_auth_and_rate_limit_records(
            db_session,
            now=now,
            rate_limit_retention_hours=24,
        )
        assert counts["console_sessions_deleted"] >= 1
        assert counts["login_rate_limits_deleted"] == 1
        assert counts["api_rate_limits_deleted"] == 1
        assert db_session.get(ConsoleSession, "a" * 64) is None
        assert db_session.get(ConsoleSession, "b" * 64) is not None
        assert db_session.get(LoginRateLimit, "c" * 64) is None
        assert db_session.get(LoginRateLimit, "d" * 64) is not None
        assert db_session.get(ApiRateLimit, "org:old:jobs") is None
        assert db_session.get(ApiRateLimit, "org:new:jobs") is not None
