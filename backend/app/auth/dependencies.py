"""Central FastAPI authorization dependencies for multi-tenant endpoints."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.api.routes.auth import require_verified_user_session
from app.auth.permissions import Permission, has_permission, permissions_for_role
from app.models.console_auth import ConsoleSession
from app.models.identity import Organization, OrganizationMembership, User
from app.services.auth_service import VerifiedSessionContext


@dataclass(frozen=True)
class OrganizationContext:
    """Server-verified tenant, user, membership, and permission context."""

    session: ConsoleSession
    user: User
    organization: Organization
    membership: OrganizationMembership
    permissions: frozenset[Permission]

    @property
    def organization_id(self) -> uuid.UUID:
        return self.organization.id

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id


def require_authenticated_user(
    ctx: Annotated[VerifiedSessionContext, Depends(require_verified_user_session)],
) -> VerifiedSessionContext:
    """Require an active, non-revoked session bound to an active User."""
    if ctx.user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive.",
        )
    return ctx


def require_active_organization(
    ctx: Annotated[VerifiedSessionContext, Depends(require_authenticated_user)],
) -> OrganizationContext:
    """Require a verified active non-legacy Organization and active membership."""
    if (
        ctx.active_organization is None
        or ctx.active_membership is None
        or ctx.active_organization.status != "active"
        or ctx.active_organization.is_legacy
        or ctx.active_membership.status != "active"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active organization membership selected.",
        )
    return OrganizationContext(
        session=ctx.session,
        user=ctx.user,
        organization=ctx.active_organization,
        membership=ctx.active_membership,
        permissions=permissions_for_role(ctx.active_membership.role),
    )


def require_permission(
    permission: Permission,
) -> Callable[[OrganizationContext], OrganizationContext]:
    """Build a FastAPI dependency enforcing a specific organization permission."""

    def _dependency(
        org_ctx: Annotated[OrganizationContext, Depends(require_active_organization)],
    ) -> OrganizationContext:
        if not has_permission(org_ctx.membership.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {permission.value}",
            )
        return org_ctx

    return _dependency
