"""Organization overview and member management service (M7.4)."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.dependencies import OrganizationContext
from app.auth.permissions import Permission
from app.models.identity import Organization, OrganizationMembership, User
from app.services.audit_service import record_security_audit_event
from app.services.auth_service import (
    AuthConflictError,
    AuthForbiddenError,
    update_membership_role_or_status,
)


class OrganizationNotFoundError(Exception):
    """Raised when an organization cannot be found."""


class MembershipNotFoundError(Exception):
    """Raised when a membership or target user cannot be found in the active organization."""


class MembershipConflictError(Exception):
    """Raised when a membership operation violates uniqueness or last-owner rules."""


class MembershipForbiddenError(Exception):
    """Raised when caller lacks privilege for owner-level membership changes."""


def get_organization_detail(
    db: Session,
    *,
    org_ctx: OrganizationContext,
) -> tuple[Organization, int]:
    """Return the active organization and its active/suspended member count."""
    org = db.get(Organization, org_ctx.organization_id)
    if org is None or org.is_legacy:
        raise OrganizationNotFoundError(f"Organization '{org_ctx.organization_id}' not found.")
    member_count = int(
        db.scalar(
            select(func.count(OrganizationMembership.id)).where(
                OrganizationMembership.organization_id == org_ctx.organization_id,
                OrganizationMembership.status != "revoked",
            )
        )
        or 0
    )
    return org, member_count


def update_organization_name(
    db: Session,
    *,
    org_ctx: OrganizationContext,
    name: str,
) -> tuple[Organization, int]:
    """Update the active organization's display name."""
    clean_name = name.strip()
    if len(clean_name) < 2:
        raise ValueError("Organization name must be at least 2 characters.")
    org = db.get(Organization, org_ctx.organization_id)
    if org is None or org.is_legacy:
        raise OrganizationNotFoundError(f"Organization '{org_ctx.organization_id}' not found.")
    previous_name = org.name
    org.name = clean_name
    record_security_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=org_ctx.user_id,
        event_type="organization.updated",
        resource_type="organization",
        resource_id=str(org.id),
        metadata={"previous_name": previous_name, "name": clean_name},
    )
    db.commit()
    db.refresh(org)
    return get_organization_detail(db, org_ctx=org_ctx)


def list_organization_members(
    db: Session,
    *,
    organization_id: uuid.UUID,
) -> list[tuple[OrganizationMembership, User]]:
    """List all non-revoked memberships for the given organization."""
    rows = db.execute(
        select(OrganizationMembership, User)
        .join(User, OrganizationMembership.user_id == User.id)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.status != "revoked",
        )
        .order_by(OrganizationMembership.created_at.asc())
    ).all()
    return [(membership, user) for membership, user in rows]


def add_organization_member(
    db: Session,
    *,
    org_ctx: OrganizationContext,
    email: str,
    role: str,
) -> tuple[OrganizationMembership, User]:
    """Add an existing active registered user to the active organization by exact email."""
    if role == "owner" and Permission.ORG_ADMIN not in org_ctx.permissions:
        raise MembershipForbiddenError("Only an organization Owner can assign the owner role.")

    # Consistent lock ordering: Organization row first, then membership lookup/mutation.
    org_stmt = select(Organization).where(Organization.id == org_ctx.organization_id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        org_stmt = org_stmt.with_for_update()
    if db.scalar(org_stmt) is None:
        raise OrganizationNotFoundError(f"Organization '{org_ctx.organization_id}' not found.")

    normalized_email = email.strip().lower()
    target_user = db.scalar(
        select(User).where(
            User.email == normalized_email,
            User.status == "active",
        )
    )
    if target_user is None:
        raise MembershipNotFoundError(
            "No active registered user found for that email address."
        )

    existing = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == org_ctx.organization_id,
            OrganizationMembership.user_id == target_user.id,
        )
    )
    if existing is not None:
        if existing.status != "revoked":
            raise MembershipConflictError(
                "User already has a membership in this organization."
            )
        existing.role = role
        existing.status = "active"
        record_security_audit_event(
            db,
            organization_id=org_ctx.organization_id,
            actor_user_id=org_ctx.user_id,
            event_type="membership.added",
            resource_type="organization_membership",
            resource_id=str(existing.id),
            metadata={"target_user_id": str(target_user.id), "role": role},
        )
        db.commit()
        db.refresh(existing)
        return existing, target_user

    membership = OrganizationMembership(
        organization_id=org_ctx.organization_id,
        user_id=target_user.id,
        role=role,
        status="active",
    )
    db.add(membership)
    db.flush()
    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        actor_user_id=org_ctx.user_id,
        event_type="membership.added",
        resource_type="organization_membership",
        resource_id=str(membership.id),
        metadata={"target_user_id": str(target_user.id), "role": role},
    )
    db.commit()
    db.refresh(membership)
    return membership, target_user


def update_organization_member(
    db: Session,
    *,
    org_ctx: OrganizationContext,
    membership_id: uuid.UUID,
    new_role: str | None,
    new_status: str | None,
) -> tuple[OrganizationMembership, User]:
    """Update a member's role or status within the active organization."""
    if new_role is None and new_status is None:
        raise ValueError("At least one of role or status must be provided.")

    membership = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.id == membership_id,
            OrganizationMembership.organization_id == org_ctx.organization_id,
        )
    )
    if membership is None or membership.status == "revoked":
        raise MembershipNotFoundError(f"Membership '{membership_id}' not found.")

    if (
        membership.role == "owner" or new_role == "owner"
    ) and Permission.ORG_ADMIN not in org_ctx.permissions:
        raise MembershipForbiddenError(
            "Only an organization Owner can modify or assign the owner role."
        )

    previous_role = membership.role
    previous_status = membership.status
    try:
        updated = update_membership_role_or_status(
            db,
            organization_id=org_ctx.organization_id,
            user_id=membership.user_id,
            new_role=new_role,
            new_status=new_status,
        )
    except AuthConflictError as exc:
        raise MembershipConflictError(str(exc)) from exc
    except AuthForbiddenError as exc:
        raise MembershipNotFoundError(str(exc)) from exc

    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        actor_user_id=org_ctx.user_id,
        event_type="membership.updated",
        resource_type="organization_membership",
        resource_id=str(updated.id),
        metadata={
            "target_user_id": str(updated.user_id),
            "previous_role": previous_role,
            "role": updated.role,
            "previous_status": previous_status,
            "status": updated.status,
        },
        commit=True,
    )

    user = db.get(User, updated.user_id)
    if user is None:
        raise MembershipNotFoundError(f"Membership '{membership_id}' not found.")
    return updated, user


def remove_organization_member(
    db: Session,
    *,
    org_ctx: OrganizationContext,
    membership_id: uuid.UUID,
) -> OrganizationMembership:
    """Revoke a member's access to the active organization, protecting the last owner."""
    membership = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.id == membership_id,
            OrganizationMembership.organization_id == org_ctx.organization_id,
        )
    )
    if membership is None or membership.status == "revoked":
        raise MembershipNotFoundError(f"Membership '{membership_id}' not found.")

    if membership.role == "owner" and Permission.ORG_ADMIN not in org_ctx.permissions:
        raise MembershipForbiddenError("Only an organization Owner can remove an owner.")

    try:
        removed = update_membership_role_or_status(
            db,
            organization_id=org_ctx.organization_id,
            user_id=membership.user_id,
            new_status="revoked",
        )
    except AuthConflictError as exc:
        raise MembershipConflictError(str(exc)) from exc
    except AuthForbiddenError as exc:
        raise MembershipNotFoundError(str(exc)) from exc

    record_security_audit_event(
        db,
        organization_id=org_ctx.organization_id,
        actor_user_id=org_ctx.user_id,
        event_type="membership.removed",
        resource_type="organization_membership",
        resource_id=str(removed.id),
        metadata={"target_user_id": str(removed.user_id), "previous_role": membership.role},
        commit=True,
    )
    return removed
