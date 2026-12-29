"""API v1 endpoints for AgentDefinitions and AgentRuns."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.rate_limit import enforce_route_rate_limit
from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.agent import (
    AgentCreateRequest,
    AgentListResponse,
    AgentResponse,
    AgentRunCreateRequest,
    AgentRunListResponse,
    AgentRunResponse,
    AgentUpdateRequest,
)
from app.services.agent_service import (
    AgentNameConflictError,
    AgentNotFoundError,
    create_agent,
    get_agent,
    list_agents,
    update_agent,
)
from app.services.run_service import (
    AgentRunNotFoundError,
    execute_agent_run,
    get_run,
    list_runs_for_agent,
)

router = APIRouter(
    prefix="/api/v1/agents",
    tags=["agents"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new agent definition",
)
def register_agent(
    payload: AgentCreateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_WRITE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentResponse:
    """Create and persist a new AgentDefinition."""
    if (
        payload.model_provider == "test"
        and settings.environment in {"staging", "production"}
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The 'test' model provider is not permitted in staging or production.",
        )
    try:
        agent = create_agent(db, payload, organization_id=org_ctx.organization_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except AgentNameConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return AgentResponse.model_validate(agent)


@router.get(
    "",
    response_model=AgentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List registered agent definitions",
)
def get_agents(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AgentListResponse:
    """Return a paginated list of AgentDefinitions."""
    items, total = list_agents(
        db,
        organization_id=org_ctx.organization_id,
        limit=limit,
        offset=offset,
    )
    return AgentListResponse(
        items=[AgentResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/runs",
    response_model=AgentRunResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Execute an agent run",
)
async def create_agent_run(
    payload: AgentRunCreateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_EXECUTE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentRunResponse:
    """Execute a registered agent and persist the AgentRun record."""
    enforce_route_rate_limit(
        db,
        settings,
        endpoint_group="agent_runs",
        organization_id=org_ctx.organization_id,
        user_id=org_ctx.user_id,
    )
    try:
        run = await execute_agent_run(
            db,
            settings,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    return AgentRunResponse.model_validate(run)


@router.get(
    "/runs/{run_id}",
    response_model=AgentRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Get an agent run by ID",
)
def get_agent_run(
    run_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> AgentRunResponse:
    """Fetch a persisted AgentRun by ID."""
    try:
        run = get_run(db, run_id, organization_id=org_ctx.organization_id)
    except AgentRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return AgentRunResponse.model_validate(run)


@router.get(
    "/{agent_id}",
    response_model=AgentResponse,
    status_code=status.HTTP_200_OK,
    summary="Get an agent definition by ID",
)
def get_agent_by_id(
    agent_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> AgentResponse:
    """Fetch a single AgentDefinition by ID."""
    try:
        agent = get_agent(db, agent_id, organization_id=org_ctx.organization_id)
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return AgentResponse.model_validate(agent)


@router.patch(
    "/{agent_id}",
    response_model=AgentResponse,
    status_code=status.HTTP_200_OK,
    summary="Update an agent definition",
)
def patch_agent(
    agent_id: uuid.UUID,
    payload: AgentUpdateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_WRITE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentResponse:
    """Update an existing AgentDefinition."""
    try:
        agent = update_agent(
            db,
            agent_id,
            payload,
            organization_id=org_ctx.organization_id,
            environment=settings.environment,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    return AgentResponse.model_validate(agent)


@router.get(
    "/{agent_id}/runs",
    response_model=AgentRunListResponse,
    status_code=status.HTTP_200_OK,
    summary="List runs for an agent",
)
def get_agent_runs(
    agent_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AgentRunListResponse:
    """Return a paginated list of runs for a registered agent."""
    try:
        items, total = list_runs_for_agent(
            db,
            agent_id,
            organization_id=org_ctx.organization_id,
            limit=limit,
            offset=offset,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return AgentRunListResponse(
        items=[AgentRunResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )
