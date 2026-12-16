"""Health and readiness endpoints."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from app.core.config import Settings, get_settings
from app.db.session import check_database_connection, get_db_engine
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
