"""Organization overview and member management endpoints (M7.4)."""

import uuid
from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    OrganizationContext,
    require_active_organization,
    require_permission,
)
from app.auth.permissions import Permission
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.audit_log import SecurityAuditLogListResponse, SecurityAuditLogResponse
from app.schemas.organization import (
    MembershipStatus,
    OrganizationDetailResponse,
    OrganizationMemberAddRequest,
    OrganizationMemberListResponse,
    OrganizationMemberResponse,
    OrganizationMemberUpdateRequest,
    OrganizationRole,
    OrganizationUpdateRequest,
)
from app.services.audit_service import list_security_audit_logs
from app.services.organization_service import (
    MembershipConflictError,
    MembershipForbiddenError,
    MembershipNotFoundError,
    OrganizationNotFoundError,
    add_organization_member,
    get_organization_detail,
    list_organization_members,
    remove_organization_member,
    update_organization_member,
    update_organization_name,
)

router = APIRouter(
    prefix="/api/v1/organizations",
    tags=["organizations"],
    dependencies=[Depends(require_api_key)],
)


def _to_member_response(
    membership_id: uuid.UUID,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    email: str,
    full_name: str,
    user_status: str,
    role: str,
    mem_status: str,
    created_at: object,
    updated_at: object,
) -> OrganizationMemberResponse:
    return OrganizationMemberResponse.model_validate({
        "id": membership_id,
        "organization_id": organization_id,
        "user_id": user_id,
        "email": email,
        "full_name": full_name,
        "user_status": user_status,
        "role": cast(OrganizationRole, role),
        "status": cast(MembershipStatus, mem_status),
        "created_at": created_at,
        "updated_at": updated_at,
    })


@router.get(
    "/current",
    response_model=OrganizationDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get active organization details and member count",
)
def get_current_organization(
    org_ctx: Annotated[OrganizationContext, Depends(require_active_organization)],
    db: Annotated[Session, Depends(get_db)],
) -> OrganizationDetailResponse:
    """Return overview metadata for the session's active organization."""
    try:
        org, member_count = get_organization_detail(db, org_ctx=org_ctx)
    except OrganizationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return OrganizationDetailResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        status=org.status,
        is_legacy=org.is_legacy,
        member_count=member_count,
        current_user_role=cast(OrganizationRole, org_ctx.membership.role),
        current_membership_status=cast(MembershipStatus, org_ctx.membership.status),
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


@router.patch(
    "/current",
    response_model=OrganizationDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Update active organization name (Owner only)",
)
def patch_current_organization(
    payload: OrganizationUpdateRequest,
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
) -> OrganizationDetailResponse:
    """Update the active organization's name."""
    try:
        org, member_count = update_organization_name(db, org_ctx=org_ctx, name=payload.name)
    except OrganizationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return OrganizationDetailResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        status=org.status,
        is_legacy=org.is_legacy,
        member_count=member_count,
        current_user_role=cast(OrganizationRole, org_ctx.membership.role),
        current_membership_status=cast(MembershipStatus, org_ctx.membership.status),
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


@router.get(
    "/current/members",
    response_model=OrganizationMemberListResponse,
    status_code=status.HTTP_200_OK,
    summary="List members of the active organization",
)
def get_current_organization_members(
    org_ctx: Annotated[OrganizationContext, Depends(require_active_organization)],
    db: Annotated[Session, Depends(get_db)],
) -> OrganizationMemberListResponse:
    """Return all active/suspended members of the session's active organization."""
    pairs = list_organization_members(db, organization_id=org_ctx.organization_id)
    items = [
        _to_member_response(
            m.id,
            m.organization_id,
            m.user_id,
            u.email,
            u.full_name,
            u.status,
            m.role,
            m.status,
            m.created_at,
            m.updated_at,
        )
        for m, u in pairs
    ]
    return OrganizationMemberListResponse(items=items, total=len(items))


@router.post(
    "/current/members",
    response_model=OrganizationMemberResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add an existing registered user to the active organization",
)
def create_current_organization_member(
    payload: OrganizationMemberAddRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.MEMBERS_MANAGE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrganizationMemberResponse:
    """Add an existing active registered user to the active organization."""
    try:
        m, u = add_organization_member(
            db,
            org_ctx=org_ctx,
            email=payload.email,
            role=payload.role,
        )
    except MembershipForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MembershipConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return _to_member_response(
        m.id,
        m.organization_id,
        m.user_id,
        u.email,
        u.full_name,
        u.status,
        m.role,
        m.status,
        m.created_at,
        m.updated_at,
    )


@router.patch(
    "/current/members/{membership_id}",
    response_model=OrganizationMemberResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a member's role or status in the active organization",
)
def patch_current_organization_member(
    membership_id: uuid.UUID,
    payload: OrganizationMemberUpdateRequest,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.MEMBERS_MANAGE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> OrganizationMemberResponse:
    """Update a membership's role or status, enforcing last-owner protection."""
    try:
        m, u = update_organization_member(
            db,
            org_ctx=org_ctx,
            membership_id=membership_id,
            new_role=payload.role,
            new_status=payload.status,
        )
    except MembershipForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MembershipConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    return _to_member_response(
        m.id,
        m.organization_id,
        m.user_id,
        u.email,
        u.full_name,
        u.status,
        m.role,
        m.status,
        m.created_at,
        m.updated_at,
    )


@router.delete(
    "/current/members/{membership_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member from the active organization",
)
def delete_current_organization_member(
    membership_id: uuid.UUID,
    org_ctx: Annotated[
        OrganizationContext, Depends(require_permission(Permission.MEMBERS_MANAGE))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Revoke a member's access to the active organization, protecting the last owner."""
    try:
        remove_organization_member(db, org_ctx=org_ctx, membership_id=membership_id)
    except MembershipForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except MembershipNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MembershipConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/current/audit-logs",
    response_model=SecurityAuditLogListResponse,
    status_code=status.HTTP_200_OK,
    summary="List tenant-scoped security audit logs (Owner only)",
)
def get_current_organization_audit_logs(
    org_ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.ORG_ADMIN))],
    db: Annotated[Session, Depends(get_db)],
    event_type: Annotated[str | None, Query(max_length=64)] = None,
    start_at: Annotated[datetime | None, Query()] = None,
    end_at: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SecurityAuditLogListResponse:
    """Return paginated tenant-scoped security audit logs for the active organization."""
    if start_at is not None and end_at is not None and start_at > end_at:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="start_at must be less than or equal to end_at.",
        )
    items, total = list_security_audit_logs(
        db,
        organization_id=org_ctx.organization_id,
        event_type=event_type,
        start_at=start_at,
        end_at=end_at,
        limit=limit,
        offset=offset,
    )
    return SecurityAuditLogListResponse(
        items=[SecurityAuditLogResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )
