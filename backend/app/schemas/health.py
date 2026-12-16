"""Health and readiness response schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Service liveness response."""

    status: Literal["ok"] = "ok"
    service: str = Field(min_length=1)
    version: str = Field(min_length=1)
    environment: str = Field(min_length=1)
    timestamp: datetime


class ReadinessChecks(BaseModel):
    """Dependency check statuses."""

    database: Literal["ok", "unavailable"]


class ReadinessResponse(BaseModel):
    """Service readiness response."""

    status: Literal["ready", "not_ready"]
    service: str = Field(min_length=1)
    checks: ReadinessChecks
    timestamp: datetime
