"""Pydantic response schemas for tenant-scoped SecurityAuditLog queries."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class SecurityAuditLogResponse(BaseModel):
    """Single tenant-scoped security audit event."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    event_type: str
    resource_type: str | None
    resource_id: str | None
    request_id: str | None
    safe_metadata: dict[str, Any]
    created_at: datetime


class SecurityAuditLogListResponse(BaseModel):
    """Paginated list of tenant-scoped security audit events."""

    items: list[SecurityAuditLogResponse]
    total: int
    limit: int
    offset: int
