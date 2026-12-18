"""M8.3 security hardening tests (SEC-04..SEC-07, SEC-09, SEC-14)."""

import json
import logging
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.logging import JsonLogFormatter, redact_sensitive_data
from app.main import create_app


def test_legacy_console_auth_routes_removed(client: TestClient) -> None:
    """AEGIS-SEC-05: Legacy /api/v1/console-auth/* endpoints must be removed (404)."""
    for path in (
        "/api/v1/console-auth/login-attempt",
        "/api/v1/console-auth/sessions",
        "/api/v1/console-auth/sessions/verify",
        "/api/v1/console-auth/sessions/revoke",
    ):
        res = client.post(path, json={})
        assert res.status_code == 404


def test_public_registration_policy_defaults_and_enforcement(tmp_path: Path) -> None:
    """AEGIS-SEC-04: Public registration defaults false in staging/prod and returns 403."""
    db_url = f"sqlite:///{(tmp_path / 'reg.db').as_posix()}"
    prod_settings = Settings(
        environment="production",
        database_url=db_url,
        api_key=SecretStr("prod-api-key"),
    )
    assert prod_settings.is_public_registration_allowed is False

    staging_settings = Settings(
        environment="staging",
        database_url=db_url,
        api_key=SecretStr("staging-api-key"),
    )
    assert staging_settings.is_public_registration_allowed is False

    dev_settings = Settings(
        environment="development",
        database_url=db_url,
        api_key=SecretStr("dev-api-key"),
    )
    assert dev_settings.is_public_registration_allowed is True

    prod_override = Settings(
        environment="production",
        database_url=db_url,
        api_key=SecretStr("prod-api-key"),
        allow_public_registration=True,
    )
    assert prod_override.is_public_registration_allowed is True

    app = create_app(prod_settings)
    with TestClient(app) as tc:
        res = tc.post(
            "/api/v1/auth/register",
            headers={"X-API-Key": "prod-api-key"},
            json={
                "email": "blocked@aegis.test",
                "password": "StrongPassword!123",
                "full_name": "Blocked User",
            },
        )
        assert res.status_code == 403
        assert "disabled" in res.json()["detail"].lower()


def test_security_headers_and_api_cache_control(client: TestClient) -> None:
    """AEGIS-SEC-06: Responses include hardening headers and no-store on /api/v1/*."""
    health = client.get("/health")
    assert health.status_code == 200
    assert health.headers.get("X-Content-Type-Options") == "nosniff"
    assert health.headers.get("X-Frame-Options") == "DENY"
    assert health.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "Cache-Control" not in health.headers

    api_res = client.get("/api/v1/agents")
    assert api_res.headers.get("X-Content-Type-Options") == "nosniff"
    assert api_res.headers.get("X-Frame-Options") == "DENY"
    assert api_res.headers.get("Cache-Control") == "no-store"


def test_api_key_rotation_accepts_current_and_previous(tmp_path: Path) -> None:
    """AEGIS-SEC-07: Both API_KEY and API_KEY_PREVIOUS are accepted during rotation."""
    db_url = f"sqlite:///{(tmp_path / 'rot.db').as_posix()}"
    settings = Settings(
        environment="test",
        database_url=db_url,
        api_key=SecretStr("new-key-value"),
        api_key_previous=SecretStr("old-key-value"),
    )
    app = create_app(settings)
    with TestClient(app) as tc:
        r_new = tc.post("/api/v1/auth/login", headers={"X-API-Key": "new-key-value"}, json={})
        assert r_new.status_code == 422
        r_old = tc.post("/api/v1/auth/login", headers={"X-API-Key": "old-key-value"}, json={})
        assert r_old.status_code == 422
        r_bad = tc.post("/api/v1/auth/login", headers={"X-API-Key": "wrong-key"}, json={})
        assert r_bad.status_code == 401
        assert r_bad.headers.get("WWW-Authenticate") == "ApiKey"
        r_empty = tc.post("/api/v1/auth/login", headers={"X-API-Key": ""}, json={})
        assert r_empty.status_code == 401
        from app.core.security import require_api_key

        with pytest.raises(HTTPException) as exc_info:
            require_api_key(provided_key="clé", settings=settings)
        assert exc_info.value.status_code == 401
        assert tc.post("/api/v1/auth/login", json={}).status_code == 401


def test_dict_key_secret_redaction_and_persisted_run_redaction(client: TestClient) -> None:
    """AEGIS-SEC-09: Dict-keyed secrets are redacted in redact_sensitive_data & AgentRun."""
    from tests.auth_helpers import authenticate_test_client

    nested = {"api_key": "raw-secret-123", "password": "hunter2", "nested": {"safe": "ok"}}
    scrubbed = redact_sensitive_data(nested)
    assert scrubbed["api_key"] == "[REDACTED]"
    assert scrubbed["password"] == "[REDACTED]"
    assert scrubbed["nested"]["safe"] == "ok"
    assert nested["api_key"] == "raw-secret-123"

    authenticate_test_client(client, api_key=str(client.headers["X-API-Key"]))
    ag = client.post(
        "/api/v1/agents",
        json={
            "name": "redact-agent",
            "description": "d",
            "model_provider": "test",
            "model_name": "test-model-v1",
            "system_prompt": "p",
        },
    )
    assert ag.status_code == 201
    run_res = client.post(
        "/api/v1/agents/runs",
        json={
            "agent_id": ag.json()["id"],
            "input": {
                "prompt": "token sk-proj-abc1234567890xyz",
                "context": {"api_key": "raw-secret-999"},
            },
        },
    )
    assert run_res.status_code == 201
    body = run_res.json()
    assert body["input"]["context"]["api_key"] == "[REDACTED]"
    assert "sk-proj-abc1234567890xyz" not in json.dumps(body["input"])
    assert "sk-proj-abc1234567890xyz" not in json.dumps(body["output"])


@pytest.mark.parametrize(
    ("raw_text", "expected_absent"),
    [
        ("key=sk-proj-abc1234567890xyz", "sk-proj-abc1234567890xyz"),
        ("tok=ghp_1234567890abcdefghij1234", "ghp_1234567890abcdefghij1234"),
        ("aws=AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("Authorization: Bearer super_secret_token_999", "super_secret_token_999"),
    ],
)
def test_secret_redaction_in_data_and_json_logs(
    raw_text: str,
    expected_absent: str,
) -> None:
    """AEGIS-SEC-09 / SEC-14: Secrets are scrubbed from nested payloads and JsonLogFormatter."""
    nested = {"prompt": raw_text, "items": [raw_text]}
    scrubbed = redact_sensitive_data(nested)
    assert expected_absent not in json.dumps(scrubbed)
    assert expected_absent in nested["prompt"]  # immutability preserved

    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="aegis.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="event",
        args=(),
        exc_info=None,
    )
    record.route = raw_text
    formatted = formatter.format(record)
    assert expected_absent not in formatted
