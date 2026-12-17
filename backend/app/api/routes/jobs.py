"""API v1 endpoints for durable ExecutionJobs, cancellation, retries, and metrics."""

import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.rate_limit import enforce_route_rate_limit
from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.orchestration.cancellation import request_job_cancellation
from app.orchestration.queue import (
    JobConflictError,
    JobNotFoundError,
    enqueue_job,
    get_job,
    get_job_metrics,
    list_jobs,
    list_worker_heartbeats,
    retry_job,
)
from app.orchestration.schemas import (
    JobListResponse,
    JobMetricsResponse,
    JobResponse,
    JobSubmitRequest,
    JobSubmitResponse,
    JobType,
    WorkerFleetResponse,
    WorkerHeartbeatResponse,
)
from app.orchestration.states import JobStatus
from app.services.audit_service import record_security_audit_event

router = APIRouter(
    prefix="/api/v1/jobs",
    tags=["jobs"],
    dependencies=[Depends(require_api_key)],
)


@router.post(
    "",
    response_model=JobSubmitResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit a durable background execution job",
)
def submit_job(
    payload: JobSubmitRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JobSubmitResponse:
    """Enqueue an idempotent durable ExecutionJob for worker processing."""
    enforce_route_rate_limit(
        db,
        settings,
        endpoint_group="jobs",
        organization_id=org_ctx.organization_id,
        user_id=org_ctx.user_id,
    )
    try:
        job, _created = enqueue_job(
            db,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return JobSubmitResponse(
        job_id=job.id,
        status=cast(JobStatus, job.status),
        status_url=f"/api/v1/jobs/{job.id}",
        created_at=job.created_at,
    )


@router.get(
    "/metrics",
    response_model=JobMetricsResponse,
    summary="Get operational metrics for durable jobs",
)
def read_job_metrics(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> JobMetricsResponse:
    """Return queue depth, retry totals, active workers, and latency averages."""
    return get_job_metrics(db, organization_id=org_ctx.organization_id)


@router.get(
    "/workers",
    response_model=WorkerFleetResponse,
    summary="Inspect worker fleet liveness and heartbeats",
)
def read_worker_fleet(
    db: Annotated[Session, Depends(get_db)],
    stale_after_seconds: Annotated[int, Query(ge=5, le=3600)] = 45,
) -> WorkerFleetResponse:
    """Return persisted worker heartbeats and count of currently healthy workers."""
    rows, healthy = list_worker_heartbeats(db, stale_after_seconds=stale_after_seconds)
    return WorkerFleetResponse(
        healthy_workers=healthy,
        stale_after_seconds=stale_after_seconds,
        workers=[WorkerHeartbeatResponse.model_validate(row) for row in rows],
    )


@router.get(
    "/dead-letter",
    response_model=JobListResponse,
    summary="List dead-lettered jobs",
)
def list_dead_letter_jobs(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_READ))],
    db: Annotated[Session, Depends(get_db)],
    job_type: Annotated[JobType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    """List jobs in dead_letter status with pagination."""
    items, total = list_jobs(
        db,
        organization_id=org_ctx.organization_id,
        status="dead_letter",
        job_type=job_type,
        limit=limit,
        offset=offset,
    )
    return JobListResponse(
        items=[JobResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/dead-letter/{job_id}",
    response_model=JobResponse,
    summary="Inspect a specific dead-lettered job",
)
def get_dead_letter_job(
    job_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> JobResponse:
    """Retrieve a dead-lettered job by ID."""
    try:
        job = get_job(db, job_id, organization_id=org_ctx.organization_id)
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    if job.status != "dead_letter":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"ExecutionJob '{job_id}' is not in dead_letter status.",
        )
    return JobResponse.model_validate(job)


@router.get(
    "/{job_id}",
    response_model=JobResponse,
    summary="Get durable job status and metadata",
)
def read_job(
    job_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> JobResponse:
    """Retrieve a durable ExecutionJob by ID."""
    try:
        job = get_job(db, job_id, organization_id=org_ctx.organization_id)
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return JobResponse.model_validate(job)


@router.get(
    "",
    response_model=JobListResponse,
    summary="List durable jobs with filtering and pagination",
)
def read_jobs(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_READ))],
    db: Annotated[Session, Depends(get_db)],
    job_status: Annotated[JobStatus | None, Query(alias="status")] = None,
    job_type: Annotated[JobType | None, Query()] = None,
    worker_id: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobListResponse:
    """List durable jobs filtered by status, job_type, or worker_id."""
    items, total = list_jobs(
        db,
        organization_id=org_ctx.organization_id,
        status=job_status,
        job_type=job_type,
        worker_id=worker_id,
        limit=limit,
        offset=offset,
    )
    return JobListResponse(
        items=[JobResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{job_id}/cancel",
    response_model=JobResponse,
    summary="Cancel a queued, scheduled, retrying, or running job",
)
def cancel_job(
    job_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> JobResponse:
    """Request immediate or cooperative cancellation for an ExecutionJob."""
    try:
        job = request_job_cancellation(
            db,
            job_id,
            organization_id=org_ctx.organization_id,
        )
        record_security_audit_event(
            db,
            organization_id=org_ctx.organization_id,
            actor_user_id=org_ctx.user_id,
            event_type="job.cancelled",
            resource_type="execution_job",
            resource_id=str(job.id),
            metadata={"job_id": str(job.id), "status": job.status},
            commit=True,
        )
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except JobConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return JobResponse.model_validate(job)


@router.post(
    "/{job_id}/retry",
    response_model=JobResponse,
    summary="Manually re-enqueue a failed or dead-lettered job",
)
def retry_failed_job(
    job_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.JOBS_MANAGE))],
    db: Annotated[Session, Depends(get_db)],
) -> JobResponse:
    """Reset a failed or dead_letter ExecutionJob back to queued."""
    try:
        job = retry_job(db, job_id, organization_id=org_ctx.organization_id)
    except JobNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except JobConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return JobResponse.model_validate(job)
