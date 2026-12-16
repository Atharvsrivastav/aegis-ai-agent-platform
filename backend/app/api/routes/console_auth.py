"""Authenticated backend endpoints for console session revocation and login rate limiting."""

import math
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.db.session import get_db
from app.models.console_auth import ConsoleSession, LoginRateLimit

router = APIRouter(
    prefix="/api/v1/console-auth",
    tags=["console-auth"],
    dependencies=[Depends(require_api_key)],
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class LoginAttemptCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_hash: str = Field(min_length=32, max_length=64, pattern=r"^[a-fA-F0-9]+$")
    succeeded: bool = False


class LoginAttemptCheckResponse(BaseModel):
    allowed: bool
    retry_after_seconds: int = 0
    remaining_attempts: int


class SessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id_hash: str = Field(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]+$")
    expires_at: datetime


class SessionHashRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id_hash: str = Field(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]+$")


class SessionStatusResponse(BaseModel):
    active: bool


@router.post(
    "/login-attempt",
    response_model=LoginAttemptCheckResponse,
    status_code=status.HTTP_200_OK,
    summary="Atomically check or record a console login attempt",
)
def record_or_check_login_attempt(
    payload: LoginAttemptCheckRequest,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> LoginAttemptCheckResponse:
    """Enforce PostgreSQL-backed per-client-hash login rate limiting."""
    now = datetime.now(UTC)
    max_attempts = settings.console_login_max_attempts
    window_seconds = settings.console_login_window_seconds

    stmt = select(LoginRateLimit).where(LoginRateLimit.client_hash == payload.client_hash)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    row = db.scalar(stmt)
    if payload.succeeded:
        if row is not None:
            db.delete(row)
            db.commit()
        return LoginAttemptCheckResponse(
            allowed=True,
            retry_after_seconds=0,
            remaining_attempts=max_attempts,
        )

    if row is None:
        row = LoginRateLimit(
            client_hash=payload.client_hash,
            attempt_count=1,
            window_started_at=now,
            blocked_until=None,
        )
        db.add(row)
        db.commit()
        return LoginAttemptCheckResponse(
            allowed=True,
            retry_after_seconds=0,
            remaining_attempts=max(0, max_attempts - 1),
        )

    if row.blocked_until is not None:
        blocked_until = _ensure_utc(row.blocked_until)
        if blocked_until > now:
            retry_after = max(1, math.ceil((blocked_until - now).total_seconds()))
            return LoginAttemptCheckResponse(
                allowed=False,
                retry_after_seconds=retry_after,
                remaining_attempts=0,
            )
        # Block expired -> reset window
        row.attempt_count = 0
        row.window_started_at = now
        row.blocked_until = None

    window_start = _ensure_utc(row.window_started_at)
    if (now - window_start).total_seconds() >= window_seconds:
        row.attempt_count = 1
        row.window_started_at = now
        row.blocked_until = None
        db.commit()
        return LoginAttemptCheckResponse(
            allowed=True,
            retry_after_seconds=0,
            remaining_attempts=max(0, max_attempts - 1),
        )

    row.attempt_count += 1
    if row.attempt_count > max_attempts:
        row.blocked_until = now + timedelta(seconds=window_seconds)
        db.commit()
        return LoginAttemptCheckResponse(
            allowed=False,
            retry_after_seconds=window_seconds,
            remaining_attempts=0,
        )

    db.commit()
    return LoginAttemptCheckResponse(
        allowed=True,
        retry_after_seconds=0,
        remaining_attempts=max(0, max_attempts - row.attempt_count),
    )


@router.post(
    "/sessions",
    response_model=SessionStatusResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Persist a hashed console session identifier",
)
def create_console_session(
    payload: SessionCreateRequest,
    db: Annotated[Session, Depends(get_db)],
) -> SessionStatusResponse:
    """Record a new active console session hash and prune expired rows."""
    now = datetime.now(UTC)
    db.execute(delete(ConsoleSession).where(ConsoleSession.expires_at < now))
    existing = db.get(ConsoleSession, payload.session_id_hash)
    if existing is None:
        db.add(
            ConsoleSession(
                session_id_hash=payload.session_id_hash,
                expires_at=_ensure_utc(payload.expires_at),
            )
        )
    else:
        existing.expires_at = _ensure_utc(payload.expires_at)
        existing.revoked_at = None
    db.commit()
    return SessionStatusResponse(active=True)


@router.post(
    "/sessions/verify",
    response_model=SessionStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify a console session hash is active and non-revoked",
)
def verify_console_session(
    payload: SessionHashRequest,
    db: Annotated[Session, Depends(get_db)],
) -> SessionStatusResponse:
    """Return active=True only if the session exists, is unrevoked, and is unexpired."""
    now = datetime.now(UTC)
    row = db.get(ConsoleSession, payload.session_id_hash)
    if row is None or row.revoked_at is not None:
        return SessionStatusResponse(active=False)
    if _ensure_utc(row.expires_at) <= now:
        return SessionStatusResponse(active=False)
    return SessionStatusResponse(active=True)


@router.post(
    "/sessions/revoke",
    response_model=SessionStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Revoke a console session server-side",
)
def revoke_console_session(
    payload: SessionHashRequest,
    db: Annotated[Session, Depends(get_db)],
) -> SessionStatusResponse:
    """Mark a console session as revoked so its cookie cannot be replayed."""
    now = datetime.now(UTC)
    row = db.get(ConsoleSession, payload.session_id_hash)
    if row is not None and row.revoked_at is None:
        row.revoked_at = now
        db.commit()
    return SessionStatusResponse(active=False)
