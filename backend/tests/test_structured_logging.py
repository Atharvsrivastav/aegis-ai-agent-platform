"""Tests for M7.5 structured JSON logging, correlation IDs, redaction, and worker context."""

from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.core.logging import (
    HumanLogFormatter,
    JsonLogFormatter,
    job_id_var,
    organization_id_var,
    redact_sensitive_text,
    request_id_var,
    worker_id_var,
)
from app.main import create_app


def test_secret_redaction_and_json_vs_human_formatters() -> None:
    """Verify secret scrubbing, UTC JSON formatting, exception formatting, and worker context."""
    raw = (
        "Authorization: Bearer tok123 X-API-Key=secretkey "
        "password='my-secret-pw' sk-proj-abcdef1234567890 "
        "postgresql+psycopg://aegis:super_secret_pw@postgres:5432/aegis"
    )
    scrubbed = redact_sensitive_text(raw)
    assert "tok123" not in scrubbed
    assert "secretkey" not in scrubbed
    assert "my-secret-pw" not in scrubbed
    assert "sk-proj-abcdef1234567890" not in scrubbed
    assert "super_secret_pw" not in scrubbed
    assert "[REDACTED]" in scrubbed

    json_fmt = JsonLogFormatter()
    human_fmt = HumanLogFormatter()

    rtok = request_id_var.set("req-123")
    wtok = worker_id_var.set("worker-1")
    jtok = job_id_var.set("job-456")
    otok = organization_id_var.set("org-789")
    try:
        try:
            raise RuntimeError("boom password=inline_secret")
        except RuntimeError as exc:
            record = logging.LogRecord(
                name="aegis.test",
                level=logging.ERROR,
                pathname=__file__,
                lineno=42,
                msg="Failed with api_key=my_api_key_value",
                args=(),
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            record.method = "POST"
            record.route = "/api/v1/agents"
            record.status_code = 500
            record.duration_ms = 12.34

        parsed = json.loads(json_fmt.format(record))
        assert parsed["level"] == "ERROR"
        assert parsed["logger"] == "aegis.test"
        assert parsed["request_id"] == "req-123"
        assert parsed["worker_id"] == "worker-1"
        assert parsed["job_id"] == "job-456"
        assert parsed["organization_id"] == "org-789"
        assert parsed["method"] == "POST"
        assert parsed["route"] == "/api/v1/agents"
        assert parsed["status_code"] == 500
        assert "my_api_key_value" not in parsed["message"]
        assert "inline_secret" not in parsed["exception"]

        human_line = human_fmt.format(record)
        assert "[aegis.test]" in human_line
        assert "[req=req-123]" in human_line
        assert "my_api_key_value" not in human_line
    finally:
        organization_id_var.reset(otok)
        job_id_var.reset(jtok)
        worker_id_var.reset(wtok)
        request_id_var.reset(rtok)


def test_request_correlation_id_propagation(test_settings: Settings) -> None:
    """Verify X-Request-ID is echoed and generated when absent."""
    prod_like = test_settings.model_copy(
        update={
            "environment": "staging",
            "api_key": SecretStr("test-key-logging-123"),
        }
    )
    app = create_app(prod_like)
    with TestClient(app) as client:
        r1 = client.get("/health", headers={"X-Request-ID": "corr-abc-999"})
        assert r1.status_code == 200
        assert r1.headers.get("X-Request-ID") == "corr-abc-999"

        r2 = client.get("/health")
        assert r2.status_code == 200
        assert r2.headers.get("X-Request-ID")
