"""Tests for health, readiness, configuration, and Alembic baseline."""

import contextlib
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, text
from starlette.requests import Request

from alembic import command
from app.core.config import Settings, get_settings
from app.db.session import get_db, get_db_engine
from app.main import create_app


def test_health_returns_service_metadata(client: TestClient) -> None:
    """GET /health should return 200 with service metadata."""
    response = client.get("/health")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "AEGIS"
    assert data["version"] == "0.1.0"
    assert data["environment"] == "test"
    parsed_ts = datetime.fromisoformat(data["timestamp"])
    assert parsed_ts.tzinfo is not None


def test_ready_returns_200_when_database_operational(client: TestClient) -> None:
    """GET /ready should return 200 when the database executes SELECT 1."""
    response = client.get("/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["service"] == "AEGIS"
    assert data["checks"] == {"database": "ok"}
    datetime.fromisoformat(data["timestamp"])


def test_ready_returns_503_when_database_unavailable(
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    """GET /ready should return 503 without leaking internals when DB fails."""
    app = create_app(test_settings)
    missing_dir = tmp_path / "nonexistent_dir"
    broken_engine = create_engine(f"sqlite:///{missing_dir.as_posix()}/missing.db")
    app.dependency_overrides[get_db_engine] = lambda: broken_engine

    try:
        with TestClient(app) as test_client:
            response = test_client.get("/ready")
    finally:
        broken_engine.dispose()

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    assert data["service"] == "AEGIS"
    assert data["checks"] == {"database": "unavailable"}


def test_settings_rejects_invalid_environment() -> None:
    """Settings should reject unsupported environment values."""
    with pytest.raises(ValidationError):
        Settings.model_validate({"environment": "invalid"})


def test_production_rejects_default_dev_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Staging and production must reject the default local dev database URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        Settings(_env_file=None, environment="production", debug=False)

    with pytest.raises(ValidationError, match="DATABASE_URL"):
        Settings(_env_file=None, environment="staging", debug=False)


def test_production_disables_openapi_docs_and_debug() -> None:
    """Production environment should disable interactive docs and debug mode."""
    prod_settings = Settings(
        environment="production",
        debug=True,
        database_url="postgresql+psycopg://prod_user:strong_secret@db.internal:5432/aegis",
        api_key=SecretStr("prod-strong-api-key"),
    )
    app = create_app(prod_settings)

    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.debug is False


def test_get_db_session_lifecycle_and_rollback(test_settings: Settings) -> None:
    """get_db should yield a working session, close on exit, and roll back on error."""
    app = create_app(test_settings)
    with TestClient(app):
        mock_request = MagicMock(spec=Request)
        mock_request.app = app

        gen = get_db(mock_request)
        session = next(gen)
        assert session.execute(text("SELECT 1")).scalar_one() == 1
        with pytest.raises(StopIteration):
            next(gen)

        with pytest.raises(RuntimeError, match="boom"):
            with contextlib.contextmanager(get_db)(mock_request) as err_session:
                rollback_spy = MagicMock(wraps=err_session.rollback)
                close_spy = MagicMock(wraps=err_session.close)
                err_session.rollback = rollback_spy  # type: ignore[method-assign]
                err_session.close = close_spy  # type: ignore[method-assign]
                raise RuntimeError("boom")

        rollback_spy.assert_called_once()
        close_spy.assert_called_once()


def test_alembic_upgrade_downgrade_and_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alembic baseline migration should upgrade, pass check, and downgrade cleanly."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_path.as_posix()}"

    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        alembic_cfg = Config(str(backend_dir / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        command.upgrade(alembic_cfg, "head")
        command.check(alembic_cfg)

        engine = create_engine(db_url)
        try:
            with engine.connect() as conn:
                version: str = conn.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
            assert version == "0004_tool_policies_and_audit_logs"
        finally:
            engine.dispose()

        command.downgrade(alembic_cfg, "base")
        engine = create_engine(db_url)
        try:
            with engine.connect() as conn:
                remaining = conn.execute(text("SELECT version_num FROM alembic_version")).all()
            assert remaining == []
        finally:
            engine.dispose()
    finally:
        get_settings.cache_clear()
