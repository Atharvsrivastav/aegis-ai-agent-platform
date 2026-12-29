"""Service layer for M7.1 user authentication, sessions, organizations, and bootstrap."""

import hashlib
import logging
import math
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.auth.passwords import (
    PasswordPolicyError,
    dummy_verify_password,
    hash_password,
    validate_password_policy,
    verify_password,
)
from app.auth.permissions import permissions_for_role
from app.core.config import Settings
from app.models.console_auth import ConsoleSession, LoginRateLimit
from app.models.identity import (
    Organization,
    OrganizationMembership,
    User,
    normalize_email,
)
from app.schemas.auth import (
    AuthSessionResponse,
    OrganizationSummaryResponse,
    UserProfileResponse,
)
from app.services.audit_service import record_security_audit_event

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SLUG_SANITIZE_RE = re.compile(r"[^a-z0-9-]+")


class AuthConflictError(Exception):
    """Raised on duplicate email, slug, or last-owner constraint violation."""


class AuthCredentialsError(Exception):
    """Raised on invalid credentials or inactive user (uniform message)."""


class AuthRateLimitedError(Exception):
    """Raised when login/registration attempts exceed the configured window."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many authentication attempts. Try again later.")
        self.retry_after_seconds = retry_after_seconds


class AuthSessionError(Exception):
    """Raised when a session is missing, expired, revoked, or invalid."""


class AuthForbiddenError(Exception):
    """Raised when a user lacks active membership or permission for an action."""


class BootstrapError(Exception):
    """Raised when initial owner bootstrap cannot proceed safely."""


@dataclass(frozen=True)
class VerifiedSessionContext:
    """Server-verified session, user, and active organization membership."""

    session: ConsoleSession
    user: User
    active_membership: OrganizationMembership | None
    active_organization: Organization | None
    all_memberships: list[tuple[OrganizationMembership, Organization]]


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _slugify(name: str) -> str:
    base = _SLUG_SANITIZE_RE.sub("-", name.strip().lower()).strip("-")
    return base[:90] or "org"


def _unique_org_slug(db: Session, base_name: str) -> str:
    base = _slugify(base_name)
    candidate = base
    suffix = 0
    while db.scalar(select(Organization.id).where(Organization.slug == candidate)) is not None:
        suffix += 1
        candidate = f"{base[:80]}-{secrets.token_hex(3)}" if suffix > 3 else f"{base}-{suffix}"
    return candidate


def _hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _check_or_record_rate_limit(
    db: Session,
    settings: Settings,
    *,
    client_hash: str | None,
    succeeded: bool,
) -> None:
    if not client_hash:
        return
    now = datetime.now(UTC)
    max_attempts = settings.console_login_max_attempts
    window_seconds = settings.console_login_window_seconds

    stmt = select(LoginRateLimit).where(LoginRateLimit.client_hash == client_hash)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    row = db.scalar(stmt)
    if succeeded:
        if row is not None:
            db.delete(row)
            db.commit()
        return

    if row is None:
        db.add(
            LoginRateLimit(
                client_hash=client_hash,
                attempt_count=1,
                window_started_at=now,
                blocked_until=None,
            )
        )
        db.commit()
        return

    if row.blocked_until is not None:
        blocked_until = _ensure_utc(row.blocked_until)
        if blocked_until > now:
            retry_after = max(1, math.ceil((blocked_until - now).total_seconds()))
            raise AuthRateLimitedError(retry_after)
        row.attempt_count = 0
        row.window_started_at = now
        row.blocked_until = None

    window_start = _ensure_utc(row.window_started_at)
    if (now - window_start).total_seconds() >= window_seconds:
        row.attempt_count = 1
        row.window_started_at = now
        row.blocked_until = None
        db.commit()
        return

    row.attempt_count += 1
    if row.attempt_count >= max_attempts:
        row.blocked_until = now + timedelta(seconds=window_seconds)
        db.commit()
        if row.attempt_count > max_attempts:
            raise AuthRateLimitedError(window_seconds)
        return
    db.commit()


def _assert_not_rate_limited(
    db: Session,
    *,
    client_hash: str | None,
) -> None:
    if not client_hash:
        return
    now = datetime.now(UTC)
    row = db.get(LoginRateLimit, client_hash)
    if row is not None and row.blocked_until is not None:
        blocked_until = _ensure_utc(row.blocked_until)
        if blocked_until > now:
            retry_after = max(1, math.ceil((blocked_until - now).total_seconds()))
            raise AuthRateLimitedError(retry_after)


def _load_active_memberships(
    db: Session,
    user_id: uuid.UUID,
) -> list[tuple[OrganizationMembership, Organization]]:
    rows = db.execute(
        select(OrganizationMembership, Organization)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.status == "active",
            Organization.status == "active",
            Organization.is_legacy.is_(False),
        )
        .order_by(Organization.created_at.asc())
    ).all()
    return [(m, o) for m, o in rows]


def build_auth_session_response(
    ctx: VerifiedSessionContext,
    *,
    session_token: str | None = None,
) -> AuthSessionResponse:
    """Serialize VerifiedSessionContext into AuthSessionResponse."""
    orgs = [
        OrganizationSummaryResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            status=org.status,
            role=membership.role,
            membership_status=membership.status,
            is_legacy=org.is_legacy,
        )
        for membership, org in ctx.all_memberships
    ]
    active_org_summary: OrganizationSummaryResponse | None = None
    permissions: list[str] = []
    if ctx.active_membership is not None and ctx.active_organization is not None:
        active_org_summary = OrganizationSummaryResponse(
            id=ctx.active_organization.id,
            name=ctx.active_organization.name,
            slug=ctx.active_organization.slug,
            status=ctx.active_organization.status,
            role=ctx.active_membership.role,
            membership_status=ctx.active_membership.status,
            is_legacy=ctx.active_organization.is_legacy,
        )
        permissions = sorted(str(p) for p in permissions_for_role(ctx.active_membership.role))

    return AuthSessionResponse(
        user=UserProfileResponse.model_validate(ctx.user),
        active_organization_id=(
            ctx.active_organization.id if ctx.active_organization is not None else None
        ),
        active_organization=active_org_summary,
        organizations=orgs,
        permissions=permissions,
        expires_at=_ensure_utc(ctx.session.expires_at),
        session_token=session_token,
    )


def _set_transaction_tenant_context(db: Session, organization_id: uuid.UUID) -> None:
    """Bind transaction-local PostgreSQL tenant context for FORCE RLS audit writes."""
    org_id_str = str(organization_id)
    db.info["organization_id"] = org_id_str
    if db.in_transaction() and db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('app.current_organization_id', :org_id, true)"),
            {"org_id": org_id_str},
        )


def register_user_and_organization(
    db: Session,
    settings: Settings,
    *,
    email: str,
    password: str,
    full_name: str,
    organization_name: str | None = None,
    client_hash: str | None = None,
) -> tuple[User, Organization, OrganizationMembership]:
    """Register a new active user with their own new non-legacy organization."""
    _assert_not_rate_limited(db, client_hash=client_hash)
    normalized = normalize_email(email)
    if not _EMAIL_RE.match(normalized):
        raise ValueError("Invalid email address format.")

    validate_password_policy(password)
    existing = db.scalar(select(User.id).where(User.email == normalized))
    if existing is not None:
        _check_or_record_rate_limit(db, settings, client_hash=client_hash, succeeded=False)
        raise AuthConflictError("An account with this email already exists.")

    now = datetime.now(UTC)
    org_display = (organization_name or f"{full_name.strip()}'s Workspace").strip()[:120]
    org = Organization(
        name=org_display,
        slug=_unique_org_slug(db, org_display),
        status="active",
        is_legacy=False,
        created_at=now,
        updated_at=now,
    )
    user = User(
        email=normalized,
        password_hash=hash_password(password),
        full_name=full_name.strip()[:120],
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(org)
    db.add(user)
    db.flush()

    membership = OrganizationMembership(
        organization_id=org.id,
        user_id=user.id,
        role="owner",
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(membership)
    db.flush()
    _set_transaction_tenant_context(db, org.id)
    record_security_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=user.id,
        event_type="auth.register.succeeded",
        resource_type="organization",
        resource_id=str(org.id),
        metadata={"slug": org.slug, "role": "owner"},
    )
    db.commit()
    db.refresh(org)
    db.refresh(user)
    db.refresh(membership)
    logger.info("auth.user_registered user_id=%s org_id=%s", user.id, org.id)
    return user, org, membership


def login_user(
    db: Session,
    settings: Settings,
    *,
    email: str,
    password: str,
    session_id_hash: str | None = None,
    session_ttl_seconds: int = 43200,
    client_hash: str | None = None,
) -> tuple[VerifiedSessionContext, str | None]:
    """Authenticate a user with Argon2id and create a persisted ConsoleSession."""
    _assert_not_rate_limited(db, client_hash=client_hash)
    normalized = normalize_email(email)
    user = db.scalar(select(User).where(User.email == normalized))

    if user is None:
        dummy_verify_password(password)
        _check_or_record_rate_limit(db, settings, client_hash=client_hash, succeeded=False)
        raise AuthCredentialsError("Invalid email or password.")

    valid, needs_rehash = verify_password(password, user.password_hash)
    if not valid or user.status != "active":
        _check_or_record_rate_limit(db, settings, client_hash=client_hash, succeeded=False)
        raise AuthCredentialsError("Invalid email or password.")

    _check_or_record_rate_limit(db, settings, client_hash=client_hash, succeeded=True)
    now = datetime.now(UTC)
    if needs_rehash:
        user.password_hash = hash_password(password)
    user.last_login_at = now

    memberships = _load_active_memberships(db, user.id)
    active_membership = memberships[0][0] if memberships else None
    active_org = memberships[0][1] if memberships else None

    raw_token: str | None = None
    effective_hash = session_id_hash
    if effective_hash is None:
        raw_token = secrets.token_hex(32)
        effective_hash = _hash_session_token(raw_token)

    db.execute(delete(ConsoleSession).where(ConsoleSession.expires_at < now))
    expires_at = now + timedelta(seconds=session_ttl_seconds)
    session = ConsoleSession(
        session_id_hash=effective_hash,
        user_id=user.id,
        active_organization_id=active_org.id if active_org is not None else None,
        expires_at=expires_at,
        created_at=now,
    )
    db.add(session)
    if active_org is not None:
        _set_transaction_tenant_context(db, active_org.id)
        record_security_audit_event(
            db,
            organization_id=active_org.id,
            actor_user_id=user.id,
            event_type="auth.login.succeeded",
            resource_type="organization",
            resource_id=str(active_org.id),
            metadata={"role": active_membership.role if active_membership else None},
        )
    db.commit()
    db.refresh(session)
    db.refresh(user)
    logger.info(
        "auth.login_succeeded user_id=%s active_org_id=%s",
        user.id,
        session.active_organization_id,
    )
    ctx = VerifiedSessionContext(
        session=session,
        user=user,
        active_membership=active_membership,
        active_organization=active_org,
        all_memberships=memberships,
    )
    return ctx, raw_token


def verify_user_session(db: Session, *, session_id_hash: str) -> VerifiedSessionContext:
    """Verify session existence, non-revocation, expiry, user status, and org membership."""
    now = datetime.now(UTC)
    session = db.get(ConsoleSession, session_id_hash)
    if session is None or session.revoked_at is not None or session.user_id is None:
        raise AuthSessionError("Session is missing or revoked.")
    if _ensure_utc(session.expires_at) <= now:
        raise AuthSessionError("Session has expired.")

    user = db.get(User, session.user_id)
    if user is None or user.status != "active":
        raise AuthSessionError("User account is inactive or unavailable.")

    memberships = _load_active_memberships(db, user.id)
    active_membership: OrganizationMembership | None = None
    active_org: Organization | None = None
    if session.active_organization_id is not None:
        for membership, org in memberships:
            if org.id == session.active_organization_id:
                active_membership = membership
                active_org = org
                break
        if active_membership is None:
            # Membership or organization was revoked/suspended; clear stale active org.
            session.active_organization_id = None
            db.commit()

    return VerifiedSessionContext(
        session=session,
        user=user,
        active_membership=active_membership,
        active_organization=active_org,
        all_memberships=memberships,
    )


def revoke_user_session(db: Session, *, session_id_hash: str) -> bool:
    """Revoke a ConsoleSession server-side."""
    now = datetime.now(UTC)
    session = db.get(ConsoleSession, session_id_hash)
    if session is None:
        return False
    if session.revoked_at is None:
        session.revoked_at = now
        if session.active_organization_id is not None:
            _set_transaction_tenant_context(db, session.active_organization_id)
            record_security_audit_event(
                db,
                organization_id=session.active_organization_id,
                actor_user_id=session.user_id,
                event_type="auth.logout.revoked",
                resource_type="session",
                resource_id=session_id_hash[:12],
            )
        db.commit()
        logger.info("auth.session_revoked user_id=%s", session.user_id)
    return True


def switch_active_organization(
    db: Session,
    *,
    ctx: VerifiedSessionContext,
    organization_id: uuid.UUID,
) -> VerifiedSessionContext:
    """Switch active_organization_id on the persisted session after membership check."""
    for membership, org in ctx.all_memberships:
        if org.id == organization_id:
            ctx.session.active_organization_id = org.id
            _set_transaction_tenant_context(db, org.id)
            record_security_audit_event(
                db,
                organization_id=org.id,
                actor_user_id=ctx.user.id,
                event_type="auth.organization.switched",
                resource_type="organization",
                resource_id=str(org.id),
                metadata={"role": membership.role},
            )
            db.commit()
            db.refresh(ctx.session)
            logger.info(
                "auth.org_switched user_id=%s organization_id=%s",
                ctx.user.id,
                org.id,
            )
            return VerifiedSessionContext(
                session=ctx.session,
                user=ctx.user,
                active_membership=membership,
                active_organization=org,
                all_memberships=ctx.all_memberships,
            )
    raise AuthForbiddenError("You do not have active membership in the requested organization.")


def change_user_password(
    db: Session,
    *,
    ctx: VerifiedSessionContext,
    current_password: str,
    new_password: str,
) -> None:
    """Verify current password, update Argon2id hash, and revoke other active sessions."""
    valid, _ = verify_password(current_password, ctx.user.password_hash)
    if not valid:
        raise AuthCredentialsError("Current password is incorrect.")
    try:
        validate_password_policy(new_password)
    except PasswordPolicyError as exc:
        raise ValueError(str(exc)) from exc

    now = datetime.now(UTC)
    ctx.user.password_hash = hash_password(new_password)
    other_sessions = db.scalars(
        select(ConsoleSession).where(
            ConsoleSession.user_id == ctx.user.id,
            ConsoleSession.session_id_hash != ctx.session.session_id_hash,
            ConsoleSession.revoked_at.is_(None),
        )
    ).all()
    for s in other_sessions:
        s.revoked_at = now
    if ctx.active_organization is not None:
        _set_transaction_tenant_context(db, ctx.active_organization.id)
        record_security_audit_event(
            db,
            organization_id=ctx.active_organization.id,
            actor_user_id=ctx.user.id,
            event_type="auth.password.changed",
            resource_type="user",
            resource_id=str(ctx.user.id),
        )
    db.commit()
    logger.info("auth.password_changed user_id=%s", ctx.user.id)


def update_membership_role_or_status(
    db: Session,
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    new_role: str | None = None,
    new_status: str | None = None,
) -> OrganizationMembership:
    """Update a membership while guaranteeing at least one active Owner remains."""
    # Serialize concurrent owner/membership updates per organization on PostgreSQL.
    org_stmt = select(Organization).where(Organization.id == organization_id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        org_stmt = org_stmt.with_for_update()
    if db.scalar(org_stmt) is None:
        raise AuthForbiddenError("Organization not found.")

    stmt = select(OrganizationMembership).where(
        OrganizationMembership.organization_id == organization_id,
        OrganizationMembership.user_id == user_id,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    membership = db.scalar(stmt)
    if membership is None:
        raise AuthForbiddenError("Membership not found.")

    was_active_owner = membership.role == "owner" and membership.status == "active"
    target_role = new_role if new_role is not None else membership.role
    target_status = new_status if new_status is not None else membership.status
    will_be_active_owner = target_role == "owner" and target_status == "active"

    if was_active_owner and not will_be_active_owner:
        owner_stmt = select(func.count()).select_from(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "owner",
            OrganizationMembership.status == "active",
        )
        active_owner_count = int(db.scalar(owner_stmt) or 0)
        if active_owner_count <= 1:
            raise AuthConflictError(
                "Cannot demote or deactivate the last active Owner of an organization."
            )

    membership.role = target_role
    membership.status = target_status
    db.commit()
    db.refresh(membership)
    return membership


def bootstrap_initial_owner(
    db: Session,
    *,
    organization_name: str,
    organization_slug: str,
    owner_email: str,
    owner_full_name: str,
    owner_password: str,
) -> tuple[Organization, User, OrganizationMembership]:
    """Explicitly bootstrap an initial non-legacy Organization and Owner user."""
    normalized_email = normalize_email(owner_email)
    if not _EMAIL_RE.match(normalized_email):
        raise BootstrapError("Invalid owner email format.")
    validate_password_policy(owner_password)

    clean_slug = _slugify(organization_slug)
    existing_non_legacy = db.scalar(
        select(Organization.id).where(Organization.is_legacy.is_(False))
    )
    if existing_non_legacy is not None:
        raise BootstrapError(
            "Initial organization bootstrap has already been completed."
        )
    if db.scalar(select(Organization.id).where(Organization.slug == clean_slug)) is not None:
        raise BootstrapError(f"Organization slug '{clean_slug}' already exists.")
    if db.scalar(select(User.id).where(User.email == normalized_email)) is not None:
        raise BootstrapError("Owner email already exists.")

    now = datetime.now(UTC)
    org = Organization(
        name=organization_name.strip()[:120],
        slug=clean_slug,
        status="active",
        is_legacy=False,
        created_at=now,
        updated_at=now,
    )
    user = User(
        email=normalized_email,
        password_hash=hash_password(owner_password),
        full_name=owner_full_name.strip()[:120],
        status="active",
        email_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(org)
    db.add(user)
    db.flush()

    membership = OrganizationMembership(
        organization_id=org.id,
        user_id=user.id,
        role="owner",
        status="active",
        created_at=now,
        updated_at=now,
    )
    db.add(membership)
    db.flush()
    _set_transaction_tenant_context(db, org.id)
    record_security_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=user.id,
        event_type="auth.register.succeeded",
        resource_type="organization",
        resource_id=str(org.id),
        metadata={"slug": org.slug, "role": "owner"},
    )
    db.commit()
    db.refresh(org)
    db.refresh(user)
    db.refresh(membership)
    logger.info("auth.bootstrap_completed org_id=%s owner_user_id=%s", org.id, user.id)
    return org, user, membership
