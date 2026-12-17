"""Pydantic schemas for M7.4 organization overview and member management."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OrganizationRole = Literal["owner", "admin", "developer", "viewer"]
MembershipStatus = Literal["active", "suspended", "revoked"]


class OrganizationDetailResponse(BaseModel):
    """Detailed active organization overview for the authenticated session."""

    id: uuid.UUID
    name: str
    slug: str
    status: str
    is_legacy: bool
    member_count: int = Field(ge=0)
    current_user_role: OrganizationRole
    current_membership_status: MembershipStatus
    created_at: datetime
    updated_at: datetime


class OrganizationUpdateRequest(BaseModel):
    """Request body for updating active organization settings."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=120)


class OrganizationMemberResponse(BaseModel):
    """Organization membership paired with non-sensitive user profile fields."""

    id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    user_status: str
    role: OrganizationRole
    status: MembershipStatus
    created_at: datetime
    updated_at: datetime


class OrganizationMemberListResponse(BaseModel):
    """Paginated/complete list of members for the active organization."""

    items: list[OrganizationMemberResponse]
    total: int = Field(ge=0)


class OrganizationMemberAddRequest(BaseModel):
    """Request body for adding an existing registered user to the active organization."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    role: OrganizationRole = "developer"


class OrganizationMemberUpdateRequest(BaseModel):
    """Request body for updating a member's role or status."""

    model_config = ConfigDict(extra="forbid")

    role: OrganizationRole | None = None
    status: MembershipStatus | None = None
