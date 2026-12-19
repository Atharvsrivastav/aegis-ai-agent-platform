"""API tests for Milestone 9 Phase 9.3 tenant-scoped alerting endpoints."""

from __future__ import annotations

import base64
import os
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine
from app.main import create_app
from tests.auth_helpers import authenticate_test_client


def _make_settings(tmp_path: Path, webhook_key: str | None = None) -> Settings:
    db_path = tmp_path / "alerts_api.db"
    return Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="test",
        debug=False,
        log_level="WARNING",
        database_url=f"sqlite:///{db_path}",
        api_key=SecretStr("alerts-test-api-key"),
        webhook_encryption_key=SecretStr(webhook_key) if webhook_key else None,
        webhook_encryption_key_id="v1",
    )


def test_alerts_crud_ssrf_and_secret_non_exposure(tmp_path: Path) -> None:
    enc_key = base64.b64encode(os.urandom(32)).decode("ascii")
    settings = _make_settings(tmp_path, webhook_key=enc_key)
    engine = create_db_engine(settings)
    Base.metadata.create_all(engine)
    engine.dispose()

    app = create_app(settings)
    with TestClient(app) as client:
        authenticate_test_client(client, api_key="alerts-test-api-key")

        # Reject missing currency for cost_budget_usd
        bad_currency = client.post(
            "/api/v1/alerts/rules",
            json={"name": "Bad Budget", "metric_type": "cost_budget_usd", "threshold": "10.00"},
        )
        assert bad_currency.status_code == 422

        # Reject SSRF http:// webhook URL
        bad_url = client.post(
            "/api/v1/alerts/rules",
            json={
                "name": "Bad Hook",
                "metric_type": "error_rate",
                "threshold": "0.1",
                "webhook_url": "http://127.0.0.1/hook",
            },
        )
        assert bad_url.status_code == 422

        # Create valid rule with webhook secret -> secret NEVER returned
        created = client.post(
            "/api/v1/alerts/rules",
            json={
                "name": "Daily USD Cap",
                "metric_type": "cost_budget_usd",
                "threshold": "25.00",
                "currency": "usd",
                "webhook_url": "https://hooks.example.com/aegis",
                "webhook_secret": "whsec_super_secret_value",
            },
        )
        assert created.status_code == 201, created.text
        data = created.json()
        assert data["currency"] == "USD"
        assert data["has_webhook_secret"] is True
        assert "whsec_super_secret_value" not in created.text
        assert "webhook_secret_ciphertext" not in data

        rule_id = data["id"]

        # List rules
        listed = client.get("/api/v1/alerts/rules")
        assert listed.status_code == 200
        assert listed.json()["total"] == 1

        # Update rule
        updated = client.patch(
            f"/api/v1/alerts/rules/{rule_id}",
            json={"threshold": "30.00", "is_active": True},
        )
        assert updated.status_code == 200
        assert float(updated.json()["threshold"]) == 30.0

        # List events and deliveries (empty initially)
        assert client.get("/api/v1/alerts/events").json()["total"] == 0
        assert client.get("/api/v1/alerts/deliveries").json()["total"] == 0

        # Deactivate rule
        deleted = client.delete(f"/api/v1/alerts/rules/{rule_id}")
        assert deleted.status_code == 204
