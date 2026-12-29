"""Pydantic schemas for Provider Catalog and Organization ProviderConnections."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.runtime.provider_registry import ProviderId

AuthMode = Literal["env_managed", "byok"]
ConnectionStatus = Literal["untested", "healthy", "error", "revoked"]


class ModelCapabilityResponse(BaseModel):
    """Public capability and reference pricing metadata for a model."""

    id: str
    display_name: str
    context_window: int | None
    max_output_tokens: int
    supports_temperature: bool
    supports_tools: bool
    supports_structured_output: bool
    input_cost_per_1m_usd: Decimal | None = None
    output_cost_per_1m_usd: Decimal | None = None


class ProviderCatalogEntry(BaseModel):
    """Provider specification paired with central environment availability."""

    id: ProviderId
    display_name: str
    description: str
    supports_env_managed: bool
    supports_byok: bool
    supports_model_discovery: bool
    requires_base_url: bool
    env_configured: bool
    config_fields: list[str]
    credential_fields: list[str]
    models: list[ModelCapabilityResponse]


class ProviderCatalogResponse(BaseModel):
    """List of supported providers and models for the active environment."""

    environment: str
    providers: list[ProviderCatalogEntry]


class ProviderConnectionCreateRequest(BaseModel):
    """Request to create an organization-scoped provider connection."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._ -]*$")
    provider: ProviderId
    auth_mode: AuthMode = "byok"
    credentials: dict[str, str] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)


class ProviderConnectionUpdateRequest(BaseModel):
    """Request to rotate credentials or update non-secret config on a connection."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None, min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._ -]*$"
    )
    credentials: dict[str, str] | None = None
    config: dict[str, Any] | None = None


class ProviderConnectionResponse(BaseModel):
    """Safe response representation of a ProviderConnection (never exposes secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    provider: str
    auth_mode: str
    credential_hint: str | None
    encryption_key_id: str | None
    config: dict[str, Any]
    status: str
    last_tested_at: datetime | None
    last_error: str | None
    discovered_models: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class ProviderConnectionListResponse(BaseModel):
    """List of organization-scoped provider connections."""

    items: list[ProviderConnectionResponse]
    total: int = Field(ge=0)


class ProviderConnectionTestResponse(BaseModel):
    """Outcome of a live provider connection test and optional model discovery."""

    connection_id: uuid.UUID
    ok: bool
    status: str
    message: str
    discovered_models: list[dict[str, Any]] = Field(default_factory=list)
    tested_at: datetime
