"""Authenticated user, session, and organization endpoints (M7.1)."""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.rate_limit import enforce_route_rate_limit
from app.auth.passwords import PasswordPolicyError
from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.auth import (
    AuthChangePasswordRequest,
    AuthLoginRequest,
    AuthLogoutResponse,
    AuthRegisterRequest,
    AuthSessionResponse,
    AuthSwitchOrganizationRequest,
    OrganizationSummaryResponse,
    UserProfileResponse,
)
from app.services.auth_service import (
    AuthConflictError,
    AuthCredentialsError,
    AuthForbiddenError,
    AuthRateLimitedError,
    AuthSessionError,
    VerifiedSessionContext,
    build_auth_session_response,
    change_user_password,
    login_user,
    register_user_and_organization,
    revoke_user_session,
    switch_active_organization,
    verify_user_session,
)

router = APIRouter(
    prefix="/api/v1/auth",
    tags=["auth"],
    dependencies=[Depends(require_api_key)],
)


def _resolve_session_hash(
    x_session_hash: Annotated[str | None, Header(alias="X-Session-Hash")] = None,
    x_session_token: Annotated[str | None, Header(alias="X-Session-Token")] = None,
) -> str:
    if x_session_hash:
        clean = x_session_hash.strip().lower()
        if len(clean) == 64 and all(c in "0123456789abcdef" for c in clean):
            return clean
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session hash.",
        )
    if x_session_token:
        return hashlib.sha256(x_session_token.strip().encode("utf-8")).hexdigest()
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing session credentials.",
    )


def require_verified_user_session(
    session_hash: Annotated[str, Depends(_resolve_session_hash)],
    db: Annotated[Session, Depends(get_db)],
) -> VerifiedSessionContext:
    """Validate active session, user, and active organization membership."""
    try:
        return verify_user_session(db, session_id_hash=session_hash)
    except AuthSessionError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc


@router.post(
    "/register",
    response_model=UserProfileResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user and personal organization",
)
def register(
    payload: AuthRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserProfileResponse | JSONResponse:
    if not settings.is_public_registration_allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled.",
        )
    try:
        user, _, _ = register_user_and_organization(
            db,
            settings,
            email=payload.email,
            password=payload.password,
            full_name=payload.full_name,
            organization_name=payload.organization_name,
            client_hash=payload.client_hash,
        )
    except AuthRateLimitedError as exc:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc)},
            headers={"Retry-After": str(max(1, exc.retry_after_seconds))},
        )
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (PasswordPolicyError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return UserProfileResponse.model_validate(user)


@router.post(
    "/login",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate user and create persisted session",
)
def login(
    payload: AuthLoginRequest,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthSessionResponse | JSONResponse:
    try:
        ctx, raw_token = login_user(
            db,
            settings,
            email=payload.email,
            password=payload.password,
            session_id_hash=payload.session_id_hash,
            session_ttl_seconds=payload.session_ttl_seconds,
            client_hash=payload.client_hash,
        )
    except AuthRateLimitedError as exc:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc)},
            headers={"Retry-After": str(max(1, exc.retry_after_seconds))},
        )
    except AuthCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    return build_auth_session_response(ctx, session_token=raw_token)


@router.post(
    "/logout",
    response_model=AuthLogoutResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke the current persisted session",
)
def logout(
    session_hash: Annotated[str, Depends(_resolve_session_hash)],
    db: Annotated[Session, Depends(get_db)],
) -> AuthLogoutResponse:
    revoked = revoke_user_session(db, session_id_hash=session_hash)
    return AuthLogoutResponse(revoked=revoked)


@router.get(
    "/me",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated user, active organization, and permissions",
)
def me(
    ctx: Annotated[VerifiedSessionContext, Depends(require_verified_user_session)],
) -> AuthSessionResponse:
    return build_auth_session_response(ctx)


@router.get(
    "/organizations",
    response_model=list[OrganizationSummaryResponse],
    status_code=status.HTTP_200_OK,
    summary="List active organizations for the authenticated user",
)
def list_my_organizations(
    ctx: Annotated[VerifiedSessionContext, Depends(require_verified_user_session)],
) -> list[OrganizationSummaryResponse]:
    return build_auth_session_response(ctx).organizations


@router.post(
    "/switch-organization",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Switch the active organization on the persisted session",
)
def switch_organization(
    payload: AuthSwitchOrganizationRequest,
    ctx: Annotated[VerifiedSessionContext, Depends(require_verified_user_session)],
    db: Annotated[Session, Depends(get_db)],
) -> AuthSessionResponse:
    try:
        updated = switch_active_organization(
            db,
            ctx=ctx,
            organization_id=payload.organization_id,
        )
    except AuthForbiddenError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return build_auth_session_response(updated)


@router.post(
    "/change-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change authenticated user's password and revoke other sessions",
)
def change_password(
    payload: AuthChangePasswordRequest,
    ctx: Annotated[VerifiedSessionContext, Depends(require_verified_user_session)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    enforce_route_rate_limit(
        db,
        settings,
        endpoint_group="change_password",
        organization_id=(
            ctx.active_organization.id if ctx.active_organization is not None else None
        ),
        user_id=ctx.user.id,
    )
    try:
        change_user_password(
            db,
            ctx=ctx,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
    except AuthCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
