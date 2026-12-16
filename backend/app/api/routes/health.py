"""Health and readiness endpoints."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import check_database_connection, get_db, get_db_engine
from app.orchestration.queue import list_worker_heartbeats
from app.schemas.health import HealthResponse, ReadinessChecks, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Service liveness check",
)
def health_check(
    settings: Annotated[Settings, Depends(get_settings)],
) -> HealthResponse:
    """Return service liveness metadata without checking external dependencies."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    status_code=status.HTTP_200_OK,
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "Application or required database connection is unavailable.",
        }
    },
    summary="Service readiness check",
)
def readiness_check(
    settings: Annotated[Settings, Depends(get_settings)],
    engine: Annotated[Engine, Depends(get_db_engine)],
) -> ReadinessResponse | JSONResponse:
    """Verify the application and its required database connection are operational."""
    db_ok = check_database_connection(engine)
    now = datetime.now(UTC)

    if db_ok:
        return ReadinessResponse(
            status="ready",
            service=settings.app_name,
            checks=ReadinessChecks(database="ok"),
            timestamp=now,
        )

    payload = ReadinessResponse(
        status="not_ready",
        service=settings.app_name,
        checks=ReadinessChecks(database="unavailable"),
        timestamp=now,
    )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(mode="json"),
    )


@router.get(
    "/health/orchestration",
    status_code=status.HTTP_200_OK,
    summary="Overall orchestration health (database + worker fleet liveness)",
)
def orchestration_health_check(
    settings: Annotated[Settings, Depends(get_settings)],
    engine: Annotated[Engine, Depends(get_db_engine)],
    db: Annotated[Session, Depends(get_db)],
    stale_after_seconds: Annotated[int, Query(ge=5, le=3600)] = 45,
) -> JSONResponse:
    """Check database connectivity and whether at least one worker heartbeat is fresh."""
    db_ok = check_database_connection(engine)
    now = datetime.now(UTC)
    if not db_ok:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "service": settings.app_name,
                "checks": {"database": "unavailable", "workers": "unknown"},
                "healthy_workers": 0,
                "timestamp": now.isoformat(),
            },
        )

    _rows, healthy_workers = list_worker_heartbeats(
        db, stale_after_seconds=stale_after_seconds, now=now
    )
    overall = "healthy" if healthy_workers > 0 else "degraded"
    code = (
        status.HTTP_200_OK
        if healthy_workers > 0
        else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(
        status_code=code,
        content={
            "status": overall,
            "service": settings.app_name,
            "checks": {
                "database": "ok",
                "workers": "ok" if healthy_workers > 0 else "unavailable",
            },
            "healthy_workers": healthy_workers,
            "stale_after_seconds": stale_after_seconds,
            "timestamp": now.isoformat(),
        },
    )
