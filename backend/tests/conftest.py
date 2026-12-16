"""Pytest fixtures for AEGIS backend tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app

TEST_API_KEY = "test-aegis-api-key"


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Provide isolated test settings backed by a temporary SQLite database."""
    db_path = tmp_path / "test_aegis.db"
    return Settings(
        app_name="AEGIS",
        app_version="0.1.0",
        environment="test",
        debug=False,
        log_level="WARNING",
        database_url=f"sqlite:///{db_path.as_posix()}",
        api_key=SecretStr(TEST_API_KEY),
    )


@pytest.fixture
def client(test_settings: Settings) -> Iterator[TestClient]:
    """Provide a FastAPI TestClient with active lifespan and initialized schema."""
    app = create_app(test_settings)
    with TestClient(app) as test_client:
        test_client.headers.update({"X-API-Key": TEST_API_KEY})
        Base.metadata.create_all(bind=app.state.engine)
        reg = test_client.post(
            "/api/v1/auth/register",
            json={
                "email": "default-owner@aegis.test",
                "password": "TestOwnerPassword!123",
                "full_name": "Default Owner",
                "organization_name": "Default Test Org",
            },
        )
        assert reg.status_code == 201
        login = test_client.post(
            "/api/v1/auth/login",
            json={
                "email": "default-owner@aegis.test",
                "password": "TestOwnerPassword!123",
            },
        )
        assert login.status_code == 200
        token = login.json()["session_token"]
        test_client.headers.update({"X-Session-Token": token})
        yield test_client
