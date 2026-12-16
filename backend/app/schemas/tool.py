"""Pydantic schemas for Tool Registry, ToolPolicy, and ToolAuditLog endpoints."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.tools.guard import ToolArgumentConstraints


class ToolSpecResponse(BaseModel):
    """Registered built-in tool metadata and parameter JSON schema."""

    name: str
    description: str
    parameters_schema: dict[str, Any]


class ToolListResponse(BaseModel):
    """List of available built-in tools."""

    items: list[ToolSpecResponse]


class ToolPolicyUpsertRequest(BaseModel):
    """Request body for creating or updating an agent's ToolPolicy."""

    model_config = ConfigDict(extra="forbid")

    effect: Literal["allow", "deny"]
    is_active: bool = True
    max_calls_per_run: int = Field(default=5, ge=1, le=50)
    argument_constraints: ToolArgumentConstraints = Field(
        default_factory=ToolArgumentConstraints
    )


class ToolPolicyResponse(BaseModel):
    """Response representation of a ToolPolicy."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID
    tool_name: str
    effect: str
    is_active: bool
    max_calls_per_run: int
    argument_constraints: ToolArgumentConstraints
    created_at: datetime
    updated_at: datetime


class ToolPolicyListResponse(BaseModel):
    """List of ToolPolicies for an agent."""

    items: list[ToolPolicyResponse]
    total: int = Field(ge=0)


class ToolAuditLogResponse(BaseModel):
    """Response representation of a ToolAuditLog entry."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    agent_id: uuid.UUID
    trace_id: str | None
    tool_name: str
    decision: str
    reason: str
    arguments_summary: dict[str, Any]
    execution_status: str
    duration_ms: float
    created_at: datetime


class ToolAuditLogListResponse(BaseModel):
    """Paginated list of ToolAuditLog entries."""

    items: list[ToolAuditLogResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
