"""Authenticated Evaluation Datasets, Cases, Runs, and Failure Analysis API."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.rate_limit import enforce_route_rate_limit
from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.evaluation import (
    AgentEvaluationMetricsResponse,
    EvaluationCaseCreateRequest,
    EvaluationCaseListResponse,
    EvaluationCaseResponse,
    EvaluationCaseUpdateRequest,
    EvaluationDatasetCreateRequest,
    EvaluationDatasetListResponse,
    EvaluationDatasetResponse,
    EvaluationDatasetVersionRequest,
    EvaluationRunCreateRequest,
    EvaluationRunDetailResponse,
    EvaluationRunListResponse,
    EvaluationRunSummaryResponse,
)
from app.services.agent_service import AgentNotFoundError
from app.services.evaluation_service import (
    DatasetConflictError,
    DatasetImmutableError,
    DatasetNotFoundError,
    EvaluationCaseNotFoundError,
    EvaluationRunActiveError,
    EvaluationRunNotFoundError,
    add_case,
    create_dataset,
    create_dataset_version,
    delete_case,
    get_agent_evaluation_metrics,
    get_dataset,
    get_evaluation_run,
    list_cases,
    list_datasets,
    list_evaluation_runs,
    recover_stale_evaluation_run,
    run_evaluation_suite,
    update_case,
)

router = APIRouter(
    prefix="/api/v1/evaluations",
    tags=["evaluations"],
    dependencies=[Depends(require_api_key)],
)


def _to_dataset_response(ds: object) -> EvaluationDatasetResponse:
    resp = EvaluationDatasetResponse.model_validate(ds)
    cases = getattr(ds, "cases", None)
    if isinstance(cases, list):
        resp.case_count = len(cases)
    return resp


@router.post(
    "/datasets",
    response_model=EvaluationDatasetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create version 1 of an evaluation dataset",
)
def post_dataset(
    payload: EvaluationDatasetCreateRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationDatasetResponse:
    """Create a new EvaluationDataset (v1)."""
    try:
        ds = create_dataset(db, payload, organization_id=org_ctx.organization_id)
    except DatasetConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return _to_dataset_response(ds)


@router.post(
    "/datasets/{name}/versions",
    response_model=EvaluationDatasetResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new version of an evaluation dataset",
)
def post_dataset_version(
    name: str,
    payload: EvaluationDatasetVersionRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationDatasetResponse:
    """Create the next version of a dataset, optionally copying cases."""
    try:
        ds = create_dataset_version(
            db,
            name,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except DatasetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return _to_dataset_response(ds)


@router.get(
    "/datasets",
    response_model=EvaluationDatasetListResponse,
    status_code=status.HTTP_200_OK,
    summary="List evaluation datasets",
)
def get_datasets(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    name: str | None = None,
) -> EvaluationDatasetListResponse:
    """List paginated EvaluationDatasets."""
    items, total = list_datasets(
        db,
        organization_id=org_ctx.organization_id,
        limit=limit,
        offset=offset,
        name=name,
    )
    return EvaluationDatasetListResponse(
        items=[_to_dataset_response(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/datasets/{dataset_id}",
    response_model=EvaluationDatasetResponse,
    status_code=status.HTTP_200_OK,
    summary="Get an evaluation dataset by ID",
)
def get_dataset_by_id(
    dataset_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationDatasetResponse:
    """Fetch an EvaluationDataset by ID."""
    try:
        ds = get_dataset(db, dataset_id, organization_id=org_ctx.organization_id)
    except DatasetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    return _to_dataset_response(ds)


@router.post(
    "/datasets/{dataset_id}/cases",
    response_model=EvaluationCaseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a case to a mutable evaluation dataset",
)
def post_case(
    dataset_id: uuid.UUID,
    payload: EvaluationCaseCreateRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationCaseResponse:
    """Add an EvaluationCase to a mutable dataset."""
    try:
        case = add_case(
            db,
            dataset_id,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except DatasetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (DatasetConflictError, DatasetImmutableError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return EvaluationCaseResponse.model_validate(case)


@router.get(
    "/datasets/{dataset_id}/cases",
    response_model=EvaluationCaseListResponse,
    status_code=status.HTTP_200_OK,
    summary="List cases in an evaluation dataset",
)
def get_dataset_cases(
    dataset_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> EvaluationCaseListResponse:
    """List paginated cases for a dataset."""
    try:
        items, total = list_cases(
            db,
            dataset_id,
            organization_id=org_ctx.organization_id,
            limit=limit,
            offset=offset,
        )
    except DatasetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return EvaluationCaseListResponse(
        items=[EvaluationCaseResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/datasets/{dataset_id}/cases/{case_id}",
    response_model=EvaluationCaseResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a case in a mutable evaluation dataset",
)
def patch_case(
    dataset_id: uuid.UUID,
    case_id: uuid.UUID,
    payload: EvaluationCaseUpdateRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationCaseResponse:
    """Update an EvaluationCase in a mutable dataset."""
    try:
        case = update_case(
            db,
            dataset_id,
            case_id,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except (DatasetNotFoundError, EvaluationCaseNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DatasetImmutableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return EvaluationCaseResponse.model_validate(case)


@router.delete(
    "/datasets/{dataset_id}/cases/{case_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a case from a mutable evaluation dataset",
)
def remove_case(
    dataset_id: uuid.UUID,
    case_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Delete an EvaluationCase from a mutable dataset."""
    try:
        delete_case(
            db,
            dataset_id,
            case_id,
            organization_id=org_ctx.organization_id,
        )
    except (DatasetNotFoundError, EvaluationCaseNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DatasetImmutableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/runs",
    response_model=EvaluationRunDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Execute a reproducible evaluation run",
)
async def post_evaluation_run(
    payload: EvaluationRunCreateRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> EvaluationRunDetailResponse:
    """Execute an agent against all cases in a dataset and persist results."""
    enforce_route_rate_limit(
        db,
        settings,
        endpoint_group="evaluation_runs",
        organization_id=org_ctx.organization_id,
        user_id=org_ctx.user_id,
    )
    try:
        run = await run_evaluation_suite(
            db,
            settings,
            payload,
            organization_id=org_ctx.organization_id,
        )
    except (DatasetNotFoundError, AgentNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    return EvaluationRunDetailResponse.model_validate(run)


@router.get(
    "/runs",
    response_model=EvaluationRunListResponse,
    status_code=status.HTTP_200_OK,
    summary="List evaluation runs",
)
def get_evaluation_runs(
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    agent_id: uuid.UUID | None = None,
    dataset_id: uuid.UUID | None = None,
) -> EvaluationRunListResponse:
    """List paginated EvaluationRuns."""
    items, total = list_evaluation_runs(
        db,
        organization_id=org_ctx.organization_id,
        limit=limit,
        offset=offset,
        agent_id=agent_id,
        dataset_id=dataset_id,
    )
    return EvaluationRunListResponse(
        items=[EvaluationRunSummaryResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/runs/{run_id}",
    response_model=EvaluationRunDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get an evaluation run and its per-case results",
)
def get_evaluation_run_detail(
    run_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> EvaluationRunDetailResponse:
    """Fetch an EvaluationRun with all EvaluationResults."""
    try:
        run = get_evaluation_run(db, run_id, organization_id=org_ctx.organization_id)
    except EvaluationRunNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return EvaluationRunDetailResponse.model_validate(run)


@router.post(
    "/runs/{run_id}/recover",
    response_model=EvaluationRunDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Safely finalize a stale interrupted evaluation run",
)
def post_recover_evaluation_run(
    run_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_WRITE))
    ],
    db: Annotated[Session, Depends(get_db)],
    stale_after_seconds: Annotated[int, Query(ge=1, le=86400)] = 300,
) -> EvaluationRunDetailResponse:
    """Idempotently finalize a stale pending/running EvaluationRun."""
    try:
        run = recover_stale_evaluation_run(
            db,
            run_id,
            organization_id=org_ctx.organization_id,
            stale_after_seconds=stale_after_seconds,
        )
    except EvaluationRunNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except EvaluationRunActiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return EvaluationRunDetailResponse.model_validate(run)


@router.get(
    "/agents/{agent_id}/metrics",
    response_model=AgentEvaluationMetricsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get evaluation pass-rate and failure taxonomy metrics for an agent",
)
def get_agent_eval_metrics(
    agent_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.EVALUATIONS_READ))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> AgentEvaluationMetricsResponse:
    """Return aggregated evaluation metrics and failure breakdown for an agent."""
    try:
        return get_agent_evaluation_metrics(
            db,
            agent_id,
            organization_id=org_ctx.organization_id,
        )
    except AgentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
