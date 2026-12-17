"""Authenticated Tool Registry, Policy, and Audit Log endpoints."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.tool import (
    ToolAuditLogListResponse,
    ToolAuditLogResponse,
    ToolListResponse,
    ToolPolicyListResponse,
    ToolPolicyResponse,
    ToolPolicyUpsertRequest,
    ToolSpecResponse,
)
from app.services.agent_service import AgentNotFoundError
from app.services.audit_service import record_security_audit_event
from app.services.tool_service import (
    ToolNotFoundError,
    ToolPolicyNotFoundError,
    delete_tool_policy,
    list_agent_tool_policies,
    list_tool_audit_logs,
    upsert_tool_policy,
)
from app.tools.registry import DEFAULT_TOOL_REGISTRY

router = APIRouter(
    prefix="/api/v1",
    tags=["tools"],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/tools",
    response_model=ToolListResponse,
    status_code=status.HTTP_200_OK,
    summary="List registered built-in tools",
)
def get_registered_tools(
    _org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.TOOLS_READ))],
) -> ToolListResponse:
    """Return all built-in tools and their strict parameter schemas."""
    specs = DEFAULT_TOOL_REGISTRY.list_specs()
    return ToolListResponse(
        items=[
            ToolSpecResponse(
                name=spec.name,
                description=spec.description,
                parameters_schema=spec.args_schema.model_json_schema(),
            )
            for spec in specs
        ]
    )


@router.get(
    "/tools/audit-logs",
    response_model=ToolAuditLogListResponse,
    status_code=status.HTTP_200_OK,
    summary="Query tool invocation audit logs",
)
def get_tool_audit_logs(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.TOOLS_READ))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    agent_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    tool_name: str | None = None,
    decision: Literal["allowed", "denied"] | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> ToolAuditLogListResponse:
    """Return paginated ToolAuditLog entries."""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_date must be less than or equal to end_date.",
        )
    items, total = list_tool_audit_logs(
        db,
        organization_id=org_ctx.organization_id,
        limit=limit,
        offset=offset,
        agent_id=agent_id,
        run_id=run_id,
        tool_name=tool_name,
        decision=decision,
        start_date=start_date,
        end_date=end_date,
    )
    return ToolAuditLogListResponse(
        items=[ToolAuditLogResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.put(
    "/agents/{agent_id}/tool-policies/{tool_name}",
    response_model=ToolPolicyResponse,
    status_code=status.HTTP_200_OK,
    summary="Create or update a tool permission policy for an agent",
)
def put_agent_tool_policy(
    agent_id: uuid.UUID,
    tool_name: str,
    payload: ToolPolicyUpsertRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.TOOLS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> ToolPolicyResponse:
    """Upsert a ToolPolicy for a registered agent and built-in tool."""
    try:
        policy = upsert_tool_policy(
            db,
            agent_id,
            tool_name,
            payload,
            organization_id=org_ctx.organization_id,
        )
        record_security_audit_event(
            db,
            organization_id=org_ctx.organization_id,
            actor_user_id=org_ctx.user_id,
            event_type="tool_policy.upserted",
            resource_type="tool_policy",
            resource_id=str(policy.id),
            metadata={
                "agent_id": str(agent_id),
                "tool_name": tool_name,
                "effect": payload.effect,
            },
            commit=True,
        )
    except (AgentNotFoundError, ToolNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return ToolPolicyResponse.model_validate(policy)


@router.get(
    "/agents/{agent_id}/tool-policies",
    response_model=ToolPolicyListResponse,
    status_code=status.HTTP_200_OK,
    summary="List tool permission policies for an agent",
)
def get_agent_tool_policies(
    agent_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.TOOLS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> ToolPolicyListResponse:
    """List all ToolPolicies configured for an agent."""
    try:
        items = list_agent_tool_policies(
            db,
            agent_id,
            organization_id=org_ctx.organization_id,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return ToolPolicyListResponse(
        items=[ToolPolicyResponse.model_validate(item) for item in items],
        total=len(items),
    )


@router.delete(
    "/agents/{agent_id}/tool-policies/{tool_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a tool permission policy (reverts to default-deny)",
)
def remove_agent_tool_policy(
    agent_id: uuid.UUID,
    tool_name: str,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.TOOLS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Delete a ToolPolicy for an agent and tool."""
    try:
        delete_tool_policy(
            db,
            agent_id,
            tool_name,
            organization_id=org_ctx.organization_id,
        )
        record_security_audit_event(
            db,
            organization_id=org_ctx.organization_id,
            actor_user_id=org_ctx.user_id,
            event_type="tool_policy.deleted",
            resource_type="tool_policy",
            resource_id=f"{agent_id}:{tool_name}",
            metadata={"agent_id": str(agent_id), "tool_name": tool_name},
            commit=True,
        )
    except (AgentNotFoundError, ToolPolicyNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
