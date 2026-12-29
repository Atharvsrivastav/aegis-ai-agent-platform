"""API v1 endpoints for Provider Catalog and Organization ProviderConnections."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth.dependencies import OrganizationContext, require_permission
from app.auth.permissions import Permission
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.runtime.provider_registry import list_provider_specs
from app.runtime.providers import has_env_credentials_for_provider
from app.schemas.provider import (
    ModelCapabilityResponse,
    ProviderCatalogEntry,
    ProviderCatalogResponse,
    ProviderConnectionCreateRequest,
    ProviderConnectionListResponse,
    ProviderConnectionResponse,
    ProviderConnectionTestResponse,
    ProviderConnectionUpdateRequest,
)
from app.services.provider_service import (
    ProviderConnectionConflictError,
    ProviderConnectionNotFoundError,
    ProviderConnectionValidationError,
    create_provider_connection,
    delete_provider_connection,
    list_provider_connections,
    revoke_provider_connection,
    test_provider_connection,
    update_provider_connection,
)

router = APIRouter(
    prefix="/api/v1/providers",
    tags=["providers"],
    dependencies=[Depends(require_api_key)],
)


@router.get(
    "/catalog",
    response_model=ProviderCatalogResponse,
    status_code=status.HTTP_200_OK,
    summary="List supported AI providers and model capabilities",
)
def get_provider_catalog(
    _org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProviderCatalogResponse:
    """Return environment-aware provider catalog with model capabilities and env status."""
    specs = list_provider_specs(environment=settings.environment)
    entries = [
        ProviderCatalogEntry(
            id=spec.id,
            display_name=spec.display_name,
            description=spec.description,
            supports_env_managed=spec.supports_env_managed,
            supports_byok=spec.supports_byok,
            supports_model_discovery=spec.supports_model_discovery,
            requires_base_url=spec.requires_base_url,
            env_configured=has_env_credentials_for_provider(spec.id, settings),
            config_fields=list(spec.config_fields),
            credential_fields=list(spec.credential_fields),
            models=[
                ModelCapabilityResponse(
                    id=m.id,
                    display_name=m.display_name,
                    context_window=m.context_window,
                    max_output_tokens=m.max_output_tokens,
                    supports_temperature=m.supports_temperature,
                    supports_tools=m.supports_tools,
                    supports_structured_output=m.supports_structured_output,
                    input_cost_per_1m_usd=m.input_cost_per_1m_usd,
                    output_cost_per_1m_usd=m.output_cost_per_1m_usd,
                )
                for m in spec.models
            ],
        )
        for spec in specs
    ]
    return ProviderCatalogResponse(environment=settings.environment, providers=entries)


@router.get(
    "/connections",
    response_model=ProviderConnectionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List organization provider connections",
)
def get_connections(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.AGENTS_READ))],
    db: Annotated[Session, Depends(get_db)],
) -> ProviderConnectionListResponse:
    """Return all provider connections for the active organization (secrets omitted)."""
    items = list_provider_connections(db, organization_id=org_ctx.organization_id)
    return ProviderConnectionListResponse(
        items=[ProviderConnectionResponse.model_validate(i) for i in items],
        total=len(items),
    )


@router.post(
    "/connections",
    response_model=ProviderConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization provider connection",
)
def create_connection(
    payload: ProviderConnectionCreateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProviderConnectionResponse:
    """Create a central env-managed or encrypted BYOK provider connection."""
    try:
        conn = create_provider_connection(
            db,
            settings,
            organization_id=org_ctx.organization_id,
            actor_user_id=org_ctx.user_id,
            payload=payload,
        )
    except ProviderConnectionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ProviderConnectionValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return ProviderConnectionResponse.model_validate(conn)


@router.patch(
    "/connections/{connection_id}",
    response_model=ProviderConnectionResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate credentials or update provider connection config",
)
def patch_connection(
    connection_id: uuid.UUID,
    payload: ProviderConnectionUpdateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProviderConnectionResponse:
    """Update non-secret configuration or rotate encrypted BYOK credentials."""
    try:
        conn = update_provider_connection(
            db,
            settings,
            organization_id=org_ctx.organization_id,
            connection_id=connection_id,
            actor_user_id=org_ctx.user_id,
            payload=payload,
        )
    except ProviderConnectionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProviderConnectionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ProviderConnectionValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return ProviderConnectionResponse.model_validate(conn)


@router.delete(
    "/connections/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a provider connection",
)
def delete_connection(
    connection_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Delete an unreferenced organization provider connection."""
    try:
        delete_provider_connection(
            db,
            organization_id=org_ctx.organization_id,
            connection_id=connection_id,
            actor_user_id=org_ctx.user_id,
        )
    except ProviderConnectionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProviderConnectionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/connections/{connection_id}/revoke",
    response_model=ProviderConnectionResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke a provider connection",
)
def post_revoke_connection(
    connection_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
) -> ProviderConnectionResponse:
    """Revoke a provider connection and wipe any stored encrypted credentials."""
    try:
        conn = revoke_provider_connection(
            db,
            organization_id=org_ctx.organization_id,
            connection_id=connection_id,
            actor_user_id=org_ctx.user_id,
        )
    except ProviderConnectionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProviderConnectionResponse.model_validate(conn)


@router.post(
    "/connections/{connection_id}/test",
    response_model=ProviderConnectionTestResponse,
    status_code=status.HTTP_200_OK,
    summary="Test provider connectivity and discover models",
)
async def post_test_connection(
    connection_id: uuid.UUID,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProviderConnectionTestResponse:
    """Test provider connectivity and persist discovered models."""
    try:
        conn, ok, msg, models = await test_provider_connection(
            db,
            settings,
            organization_id=org_ctx.organization_id,
            connection_id=connection_id,
            actor_user_id=org_ctx.user_id,
        )
    except ProviderConnectionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProviderConnectionTestResponse(
        connection_id=conn.id,
        ok=ok,
        status=conn.status,
        message=msg,
        discovered_models=models,
        tested_at=conn.last_tested_at or datetime.now(UTC),
    )
