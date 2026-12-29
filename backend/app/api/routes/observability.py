"""Authenticated Observability & Cost Intelligence API endpoints."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.security import require_api_key
from app.db.session import get_db
from app.runtime.schemas import ModelProvider, RunStatus
from app.schemas.observability import (
    CostSummaryResponse,
    ExecutionTraceDetail,
    ExecutionTraceSummary,
    ObservabilityHealthResponse,
    ObservabilityRunListResponse,
    ReliabilityMetricsResponse,
)
from app.services.agent_service import AgentNotFoundError
from app.services.observability_service import (
    TraceNotFoundError,
    check_observability_health,
    compute_reliability_metrics,
    get_agent_metrics,
    get_cost_summary,
    get_trace_by_run_id,
    get_trace_by_trace_id,
    list_observability_runs,
)

router = APIRouter(
    prefix="/api/v1/observability",
    tags=["observability"],
    dependencies=[Depends(require_api_key)],
)


def _validate_date_range(
    start_date: datetime | None,
    end_date: datetime | None,
) -> None:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_date must be less than or equal to end_date.",
        )


@router.get(
    "/overview",
    response_model=ReliabilityMetricsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get platform-wide reliability and cost overview",
)
def get_overview(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: ModelProvider | None = None,
    model: str | None = None,
    run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
) -> ReliabilityMetricsResponse:
    """Return aggregated reliability, latency, token, and cost metrics."""
    _validate_date_range(start_date, end_date)
    return compute_reliability_metrics(
        db,
        organization_id=org_ctx.organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=run_status,
    )


@router.get(
    "/runs",
    response_model=ObservabilityRunListResponse,
    status_code=status.HTTP_200_OK,
    summary="List traced agent runs",
)
def get_observed_runs(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: ModelProvider | None = None,
    model: str | None = None,
    run_status: Annotated[RunStatus | None, Query(alias="status")] = None,
) -> ObservabilityRunListResponse:
    """Return paginated ExecutionTrace summaries."""
    _validate_date_range(start_date, end_date)
    items, total = list_observability_runs(
        db,
        organization_id=org_ctx.organization_id,
        limit=limit,
        offset=offset,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
        status=run_status,
    )
    return ObservabilityRunListResponse(
        items=[ExecutionTraceSummary.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}",
    response_model=ExecutionTraceDetail,
    status_code=status.HTTP_200_OK,
    summary="Get execution trace and spans by run ID",
)
def get_observed_run(
    run_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> ExecutionTraceDetail:
    """Return full ExecutionTrace and spans for a given run_id."""
    try:
        trace = get_trace_by_run_id(
            db,
            run_id,
            organization_id=org_ctx.organization_id,
        )
    except TraceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return ExecutionTraceDetail.model_validate(trace)


@router.get(
    "/traces/{trace_id}",
    response_model=ExecutionTraceDetail,
    status_code=status.HTTP_200_OK,
    summary="Get execution trace and spans by trace ID",
)
def get_trace(
    trace_id: str,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> ExecutionTraceDetail:
    """Return full ExecutionTrace and spans for a given trace_id."""
    try:
        trace = get_trace_by_trace_id(
            db,
            trace_id,
            organization_id=org_ctx.organization_id,
        )
    except TraceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return ExecutionTraceDetail.model_validate(trace)


@router.get(
    "/agents/{agent_id}/metrics",
    response_model=ReliabilityMetricsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get reliability metrics for a specific agent",
)
def get_agent_reliability_metrics(
    agent_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> ReliabilityMetricsResponse:
    """Return reliability, latency, token, and cost metrics for an agent."""
    _validate_date_range(start_date, end_date)
    try:
        return get_agent_metrics(
            db,
            agent_id,
            organization_id=org_ctx.organization_id,
            start_date=start_date,
            end_date=end_date,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc


@router.get(
    "/costs",
    response_model=CostSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Get cost breakdown by provider, model, and pricing version",
)
def get_costs(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.COSTS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    agent_id: uuid.UUID | None = None,
    provider: ModelProvider | None = None,
    model: str | None = None,
) -> CostSummaryResponse:
    """Return aggregated cost intelligence breakdown."""
    _validate_date_range(start_date, end_date)
    return get_cost_summary(
        db,
        organization_id=org_ctx.organization_id,
        start_date=start_date,
        end_date=end_date,
        agent_id=agent_id,
        provider=provider,
        model=model,
    )


@router.get(
    "/health",
    response_model=ObservabilityHealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Check observability subsystem health",
)
def observability_health(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.OBSERVABILITY_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> ObservabilityHealthResponse:
    """Verify observability tables are operational for the active organization."""
    return check_observability_health(db, organization_id=org_ctx.organization_id)
