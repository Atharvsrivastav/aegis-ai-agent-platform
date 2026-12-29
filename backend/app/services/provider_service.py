"""Service layer for organization-scoped ProviderConnections and BYOK secret handling."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.provider_crypto import (
    ProviderCryptoError,
    decrypt_provider_credentials,
    encrypt_provider_credentials,
    mask_secret_hint,
    redact_provider_secrets,
)
from app.models.agent import AgentDefinition
from app.models.provider import ProviderConnection
from app.runtime.provider_registry import get_provider_spec
from app.runtime.providers import (
    ProviderConfigurationError,
    has_env_credentials_for_provider,
    test_and_discover_provider,
    validate_provider_url,
)
from app.schemas.provider import (
    ProviderConnectionCreateRequest,
    ProviderConnectionUpdateRequest,
)
from app.services.audit_service import record_security_audit_event


class ProviderConnectionError(Exception):
    """Base error for provider connection management."""


class ProviderConnectionNotFoundError(ProviderConnectionError):
    """Raised when a provider connection is not found in the active organization."""


class ProviderConnectionConflictError(ProviderConnectionError):
    """Raised on duplicate provider connection name within an organization."""


class ProviderConnectionValidationError(ProviderConnectionError):
    """Raised on invalid provider configuration, missing encryption key, or revoked state."""


def _require_encryption_key(settings: Settings) -> tuple[str, str]:
    if (
        settings.provider_encryption_key is None
        or not settings.provider_encryption_key.get_secret_value().strip()
    ):
        raise ProviderConnectionValidationError(
            "PROVIDER_ENCRYPTION_KEY is not configured on the server for BYOK connections."
        )
    return (
        settings.provider_encryption_key.get_secret_value().strip(),
        settings.provider_encryption_key_id,
    )


def _validate_non_secret_config(
    provider: str,
    config: dict[str, Any],
    settings: Settings,
) -> dict[str, Any]:
    """Validate and sanitize non-secret provider config (blocking secret-like keys)."""
    cleaned: dict[str, Any] = {}
    allow_http = settings.environment in {"development", "test"}
    for k, v in config.items():
        lk = str(k).lower()
        if any(s in lk for s in ("key", "secret", "token", "password")):
            raise ProviderConnectionValidationError(
                f"Secret-like field '{k}' must be passed in credentials, not config."
            )
        if v is None or v == "":
            continue
        cleaned[str(k)] = v

    if provider == "openai_compatible" and "base_url" in cleaned:
        try:
            cleaned["base_url"] = validate_provider_url(
                str(cleaned["base_url"]), allow_http=allow_http
            )
        except ProviderConfigurationError as exc:
            raise ProviderConnectionValidationError(str(exc)) from exc
    elif provider == "ollama" and "base_url" in cleaned:
        try:
            cleaned["base_url"] = validate_provider_url(
                str(cleaned["base_url"]), allow_http=True
            )
        except ProviderConfigurationError as exc:
            raise ProviderConnectionValidationError(str(exc)) from exc
    elif provider == "azure_openai" and "endpoint" in cleaned:
        try:
            cleaned["endpoint"] = validate_provider_url(
                str(cleaned["endpoint"]), allow_http=allow_http, label="endpoint"
            )
        except ProviderConfigurationError as exc:
            raise ProviderConnectionValidationError(str(exc)) from exc
    return cleaned


def _build_hint(credentials: dict[str, str]) -> str | None:
    for field in ("api_key", "aws_access_key_id"):
        val = credentials.get(field, "").strip()
        if val:
            return mask_secret_hint(val)
    return None


def list_provider_connections(
    db: Session,
    *,
    organization_id: uuid.UUID,
) -> list[ProviderConnection]:
    """List all provider connections belonging to the active organization."""
    stmt = (
        select(ProviderConnection)
        .where(ProviderConnection.organization_id == organization_id)
        .order_by(ProviderConnection.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def get_provider_connection(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> ProviderConnection:
    """Fetch a provider connection scoped to the active organization."""
    conn = db.scalar(
        select(ProviderConnection).where(
            ProviderConnection.id == connection_id,
            ProviderConnection.organization_id == organization_id,
        )
    )
    if conn is None:
        raise ProviderConnectionNotFoundError(
            f"ProviderConnection '{connection_id}' was not found."
        )
    return conn


def create_provider_connection(
    db: Session,
    settings: Settings,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    payload: ProviderConnectionCreateRequest,
) -> ProviderConnection:
    """Create an organization-scoped env_managed or encrypted BYOK provider connection."""
    if payload.provider == "test" and settings.environment in {"staging", "production"}:
        raise ProviderConnectionValidationError(
            "The 'test' provider is disabled in staging and production."
        )
    spec = get_provider_spec(payload.provider)
    if spec is None:
        raise ProviderConnectionValidationError(
            f"Unsupported provider: {payload.provider}"
        )

    existing = db.scalar(
        select(ProviderConnection).where(
            ProviderConnection.organization_id == organization_id,
            ProviderConnection.name == payload.name,
        )
    )
    if existing is not None:
        raise ProviderConnectionConflictError(
            f"Provider connection '{payload.name}' already exists in this organization."
        )

    clean_config = _validate_non_secret_config(payload.provider, payload.config, settings)
    conn_id = uuid.uuid4()
    now = datetime.now(UTC)

    encrypted_creds: bytes | None = None
    key_id: str | None = None
    hint: str | None = None

    if payload.auth_mode == "byok":
        if not spec.supports_byok:
            raise ProviderConnectionValidationError(
                f"Provider '{payload.provider}' does not support BYOK mode."
            )
        if spec.credential_fields:
            key_b64, cur_key_id = _require_encryption_key(settings)
            try:
                encrypted_creds, key_id = encrypt_provider_credentials(
                    payload.credentials,
                    key_b64=key_b64,
                    key_id=cur_key_id,
                    organization_id=organization_id,
                    connection_id=conn_id,
                )
            except ProviderCryptoError as exc:
                raise ProviderConnectionValidationError(str(exc)) from exc
            hint = _build_hint(payload.credentials)
    else:
        if not has_env_credentials_for_provider(payload.provider, settings) and not clean_config:
            hint = "env:unconfigured"
        else:
            hint = "env:managed"

    conn = ProviderConnection(
        id=conn_id,
        organization_id=organization_id,
        name=payload.name,
        provider=payload.provider,
        auth_mode=payload.auth_mode,
        encrypted_credentials=encrypted_creds,
        encryption_key_id=key_id,
        credential_hint=hint,
        config=clean_config,
        status="untested",
        discovered_models=[],
        created_at=now,
        updated_at=now,
    )
    db.add(conn)
    record_security_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type="provider.connection.created",
        resource_type="provider_connection",
        resource_id=str(conn_id),
        metadata={"provider": payload.provider, "status": payload.auth_mode},
    )
    db.commit()
    db.refresh(conn)
    return conn


def update_provider_connection(
    db: Session,
    settings: Settings,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    payload: ProviderConnectionUpdateRequest,
) -> ProviderConnection:
    """Rotate credentials or update non-secret config on a provider connection."""
    conn = get_provider_connection(
        db, organization_id=organization_id, connection_id=connection_id
    )
    if conn.status == "revoked":
        raise ProviderConnectionValidationError(
            "Revoked provider connections cannot be updated."
        )

    if payload.name is not None and payload.name != conn.name:
        dup = db.scalar(
            select(ProviderConnection).where(
                ProviderConnection.organization_id == organization_id,
                ProviderConnection.name == payload.name,
                ProviderConnection.id != conn.id,
            )
        )
        if dup is not None:
            raise ProviderConnectionConflictError(
                f"Provider connection '{payload.name}' already exists."
            )
        conn.name = payload.name

    if payload.config is not None:
        conn.config = _validate_non_secret_config(conn.provider, payload.config, settings)
        conn.status = "untested"

    if payload.credentials is not None:
        if conn.auth_mode != "byok":
            raise ProviderConnectionValidationError(
                "Cannot store credentials on an env_managed connection."
            )
        key_b64, cur_key_id = _require_encryption_key(settings)
        try:
            encrypted_creds, key_id = encrypt_provider_credentials(
                payload.credentials,
                key_b64=key_b64,
                key_id=cur_key_id,
                organization_id=organization_id,
                connection_id=conn.id,
            )
        except ProviderCryptoError as exc:
            raise ProviderConnectionValidationError(str(exc)) from exc
        conn.encrypted_credentials = encrypted_creds
        conn.encryption_key_id = key_id
        conn.credential_hint = _build_hint(payload.credentials)
        conn.status = "untested"

    conn.updated_at = datetime.now(UTC)
    record_security_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type="provider.connection.updated",
        resource_type="provider_connection",
        resource_id=str(conn.id),
        metadata={"provider": conn.provider, "status": conn.status},
    )
    db.commit()
    db.refresh(conn)
    return conn


def revoke_provider_connection(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
) -> ProviderConnection:
    """Revoke a provider connection and wipe any stored encrypted credentials."""
    conn = get_provider_connection(
        db, organization_id=organization_id, connection_id=connection_id
    )
    conn.status = "revoked"
    conn.encrypted_credentials = None
    conn.encryption_key_id = None
    conn.credential_hint = "revoked"
    conn.last_error = "Connection revoked by administrator."
    conn.updated_at = datetime.now(UTC)
    record_security_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type="provider.connection.revoked",
        resource_type="provider_connection",
        resource_id=str(conn.id),
        metadata={"provider": conn.provider},
    )
    db.commit()
    db.refresh(conn)
    return conn


def delete_provider_connection(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
) -> None:
    """Delete a provider connection if no agents still reference it."""
    conn = get_provider_connection(
        db, organization_id=organization_id, connection_id=connection_id
    )
    ref_count = (
        db.scalar(
            select(func.count())
            .select_from(AgentDefinition)
            .where(
                AgentDefinition.organization_id == organization_id,
                AgentDefinition.provider_connection_id == connection_id,
            )
        )
        or 0
    )
    if ref_count > 0:
        raise ProviderConnectionConflictError(
            f"Cannot delete provider connection '{conn.name}' while {ref_count} "
            "agent(s) reference it. Reassign or delete those agents first."
        )
    record_security_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type="provider.connection.deleted",
        resource_type="provider_connection",
        resource_id=str(conn.id),
        metadata={
            "provider": conn.provider,
            "name": conn.name,
            "previous_status": conn.status,
        },
    )
    db.delete(conn)
    db.commit()


def resolve_connection_runtime_auth(
    conn: ProviderConnection,
    settings: Settings,
) -> tuple[dict[str, str] | None, dict[str, Any]]:
    """Decrypt BYOK credentials in memory (or return None for env_managed)."""
    if conn.status == "revoked":
        raise ProviderConfigurationError(
            f"Provider connection '{conn.name}' has been revoked."
        )
    if conn.auth_mode == "env_managed":
        return None, dict(conn.config or {})

    spec = get_provider_spec(conn.provider)
    if spec is not None and not spec.credential_fields:
        return {}, dict(conn.config or {})

    if conn.encrypted_credentials is None or conn.encryption_key_id is None:
        raise ProviderConfigurationError(
            f"Provider connection '{conn.name}' is missing encrypted credentials."
        )
    key_b64, cur_key_id = _require_encryption_key(settings)
    prev_b64 = (
        settings.provider_encryption_key_previous.get_secret_value().strip()
        if settings.provider_encryption_key_previous
        else None
    )
    try:
        creds = decrypt_provider_credentials(
            conn.encrypted_credentials,
            key_id=conn.encryption_key_id,
            current_key_b64=key_b64,
            current_key_id=cur_key_id,
            previous_key_b64=prev_b64,
            previous_key_id=settings.provider_encryption_key_previous_id,
            organization_id=conn.organization_id,
            connection_id=conn.id,
        )
    except ProviderCryptoError as exc:
        raise ProviderConfigurationError(str(exc)) from exc
    return creds, dict(conn.config or {})


async def test_provider_connection(
    db: Session,
    settings: Settings,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
) -> tuple[ProviderConnection, bool, str, list[dict[str, Any]]]:
    """Run live connectivity and model discovery against a ProviderConnection."""
    conn = get_provider_connection(
        db, organization_id=organization_id, connection_id=connection_id
    )
    now = datetime.now(UTC)
    if conn.status == "revoked":
        return conn, False, "Connection is revoked.", []

    try:
        creds, cfg = resolve_connection_runtime_auth(conn, settings)
    except (ProviderConfigurationError, ProviderConnectionValidationError) as exc:
        msg = redact_provider_secrets(str(exc))
        conn.status = "error"
        conn.last_tested_at = now
        conn.last_error = msg
        conn.updated_at = now
        db.commit()
        db.refresh(conn)
        return conn, False, msg, []

    ok, msg, models = await test_and_discover_provider(
        conn.provider,
        settings,
        credentials=creds,
        connection_config=cfg,
    )
    conn.status = "healthy" if ok else "error"
    conn.last_tested_at = now
    conn.last_error = None if ok else msg
    if models:
        conn.discovered_models = models
    conn.updated_at = now

    record_security_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type="provider.connection.tested",
        resource_type="provider_connection",
        resource_id=str(conn.id),
        metadata={"provider": conn.provider, "status": conn.status},
    )
    db.commit()
    db.refresh(conn)
    return conn, ok, msg, models
