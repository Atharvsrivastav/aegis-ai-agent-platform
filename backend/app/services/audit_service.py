"""Tenant-scoped append-only security audit logging service (AEGIS-SEC-03)."""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.core.logging import request_id_var
from app.models.audit_log import SecurityAuditLog

_ALLOWED_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "agent_id",
        "effect",
        "endpoint_group",
        "job_id",
        "name",
        "previous_name",
        "previous_role",
        "previous_status",
        "reason",
        "retry_after_seconds",
        "role",
        "slug",
        "status",
        "target_user_id",
        "tool_name",
    }
)

_SENSITIVE_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]+|password\s*=|secret\s*=|token\s*=)",
    re.IGNORECASE,
)


def sanitize_audit_metadata(raw_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only allowlisted keys and redact any secret-like string values."""
    if not raw_metadata:
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in raw_metadata.items():
        if key not in _ALLOWED_METADATA_KEYS:
            continue
        if isinstance(value, str):
            cleaned = _SENSITIVE_VALUE_RE.sub("[REDACTED]", value).strip()
            sanitized[key] = cleaned[:256]
        elif isinstance(value, (bool, int, float)) or value is None:
            sanitized[key] = value
        else:
            sanitized[key] = str(value)[:256]
    return sanitized


def record_security_audit_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    event_type: str,
    actor_user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    request_id: str | None = None,
    commit: bool = False,
) -> SecurityAuditLog | None:
    """Append a tenant-scoped SecurityAuditLog record."""
    bind = db.get_bind()
    if bind is not None and not inspect(bind).has_table(SecurityAuditLog.__tablename__):
        return None
    resolved_request_id = request_id if request_id is not None else request_id_var.get()
    entry = SecurityAuditLog(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type=event_type[:64],
        resource_type=resource_type[:64] if resource_type else None,
        resource_id=resource_id[:128] if resource_id else None,
        request_id=resolved_request_id[:64] if resolved_request_id else None,
        safe_metadata=sanitize_audit_metadata(metadata),
        created_at=datetime.now(UTC),
    )
    db.add(entry)
    if commit:
        db.commit()
        db.refresh(entry)
    return entry


def list_security_audit_logs(
    db: Session,
    *,
    organization_id: uuid.UUID,
    event_type: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[SecurityAuditLog], int]:
    """List tenant-scoped security audit logs with stable ordering and bounded pagination."""
    filters = [SecurityAuditLog.organization_id == organization_id]
    if event_type:
        filters.append(SecurityAuditLog.event_type == event_type)
    if start_at is not None:
        filters.append(SecurityAuditLog.created_at >= start_at)
    if end_at is not None:
        filters.append(SecurityAuditLog.created_at <= end_at)

    total = int(
        db.scalar(select(func.count()).select_from(SecurityAuditLog).where(*filters)) or 0
    )
    items = list(
        db.scalars(
            select(SecurityAuditLog)
            .where(*filters)
            .order_by(SecurityAuditLog.created_at.desc(), SecurityAuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total
