"""Shared FastAPI route helper for API rate-limit enforcement (AEGIS-SEC-02)."""

import uuid

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.audit_service import record_security_audit_event
from app.services.rate_limit_service import (
    ApiRateLimitedError,
    RateLimitStorageError,
    enforce_api_rate_limit,
)


def enforce_route_rate_limit(
    db: Session,
    settings: Settings,
    *,
    endpoint_group: str,
    organization_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
) -> None:
    """Enforce rate limit and convert errors into fail-closed 429/503 HTTP responses."""
    try:
        enforce_api_rate_limit(
            db,
            settings,
            endpoint_group=endpoint_group,
            organization_id=organization_id,
            user_id=user_id,
        )
    except ApiRateLimitedError as exc:
        if organization_id is not None:
            bind = db.get_bind()
            with Session(
                bind=bind, autoflush=False, autocommit=False, expire_on_commit=False
            ) as audit_db:
                record_security_audit_event(
                    audit_db,
                    organization_id=organization_id,
                    actor_user_id=user_id,
                    event_type="security.rate_limit_exceeded",
                    resource_type="endpoint_group",
                    resource_id=endpoint_group,
                    metadata={
                        "endpoint_group": endpoint_group,
                        "retry_after_seconds": exc.retry_after_seconds,
                    },
                    commit=True,
                )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except RateLimitStorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
