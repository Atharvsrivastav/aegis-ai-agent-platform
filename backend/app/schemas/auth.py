"""Pydantic schemas for M7.1 user authentication, sessions, and organizations."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class AuthRegisterRequest(BaseModel):
    """Request body for registering a new user and personal organization."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=120)
    organization_name: str | None = Field(default=None, min_length=2, max_length=120)
    client_hash: str | None = Field(
        default=None,
        min_length=32,
        max_length=64,
        pattern=r"^[a-fA-F0-9]+$",
    )


class AuthLoginRequest(BaseModel):
    """Request body for email + password authentication."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    session_id_hash: str | None = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern=r"^[a-fA-F0-9]+$",
    )
    session_ttl_seconds: int = Field(default=43200, ge=300, le=604800)
    client_hash: str | None = Field(
        default=None,
        min_length=32,
        max_length=64,
        pattern=r"^[a-fA-F0-9]+$",
    )


class AuthSwitchOrganizationRequest(BaseModel):
    """Request body to switch the active organization on the current session."""

    model_config = ConfigDict(extra="forbid")

    organization_id: uuid.UUID


class AuthChangePasswordRequest(BaseModel):
    """Request body to change the authenticated user's password."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class UserProfileResponse(BaseModel):
    """Public user profile representation (never includes password_hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    status: str
    email_verified_at: datetime | None
    last_login_at: datetime | None
    created_at: datetime


class OrganizationSummaryResponse(BaseModel):
    """Organization summary combined with the caller's membership role and status."""

    id: uuid.UUID
    name: str
    slug: str
    status: str
    role: str
    membership_status: str
    is_legacy: bool


class AuthSessionResponse(BaseModel):
    """Authenticated user, active organization, memberships, and effective permissions."""

    user: UserProfileResponse
    active_organization_id: uuid.UUID | None
    active_organization: OrganizationSummaryResponse | None
    organizations: list[OrganizationSummaryResponse]
    permissions: list[str]
    expires_at: datetime
    session_token: str | None = None


class AuthLogoutResponse(BaseModel):
    """Confirmation of server-side session revocation."""

    revoked: bool
