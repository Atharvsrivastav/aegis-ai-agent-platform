"""Shared test helpers for authenticating TestClient and seeding organizations."""

import uuid

from fastapi.testclient import TestClient


def authenticate_test_client(
    client: TestClient,
    *,
    api_key: str,
    email: str = "owner@aegis.test",
    password: str = "TestOwnerPassword!123",
    full_name: str = "Test Owner",
    organization_name: str = "Test Organization",
) -> uuid.UUID:
    """Register and log in a test user, attach headers, and return active organization_id."""
    client.headers.update({"X-API-Key": api_key})
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "organization_name": organization_name,
        },
    )
    assert reg.status_code in {201, 409}, reg.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200, login.text
    data = login.json()
    client.headers.update({"X-Session-Token": data["session_token"]})
    return uuid.UUID(data["active_organization_id"])
