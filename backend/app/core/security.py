"""API key authentication dependency for protected AEGIS endpoints."""

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader

from app.core.config import Settings, get_settings

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(
    provided_key: Annotated[str | None, Security(_api_key_header)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Validate the X-API-Key header using constant-time comparison (fail-closed)."""
    if settings.api_key is None or not settings.api_key.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API authentication is not configured.",
        )

    expected_key = settings.api_key.get_secret_value()
    previous_key = (
        settings.api_key_previous.get_secret_value()
        if settings.api_key_previous is not None
        else ""
    )

    if provided_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key.",
            headers={"WWW-Authenticate": "ApiKey"},
        )

    matches_current = secrets.compare_digest(provided_key, expected_key)
    matches_previous = bool(previous_key) and secrets.compare_digest(provided_key, previous_key)
    if not (matches_current or matches_previous):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key.",
            headers={"WWW-Authenticate": "ApiKey"},
        )
