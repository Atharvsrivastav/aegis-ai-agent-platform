"""ORM model for tenant-scoped append-only security audit logs (AEGIS-SEC-03)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Uuid, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, mapped_column

from app.db.base import Base

_JSON_VARIANT = JSON().with_variant(JSONB, "postgresql")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AuditLogImmutableError(RuntimeError):
    """Raised when application code attempts to mutate or delete a SecurityAuditLog."""


class SecurityAuditLog(Base):
    """Append-only, tenant-scoped security audit trail record."""

    __tablename__ = "security_audit_logs"
    __table_args__ = (
        Index(
            "ix_security_audit_logs_org_created",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_security_audit_logs_org_event_created",
            "organization_id",
            "event_type",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    safe_metadata: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT,
        nullable=False,
        default=dict,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )


@event.listens_for(Session, "before_flush")
def _prevent_audit_log_mutation(
    session: Session,
    _flush_context: object,
    _instances: object,
) -> None:
    """Enforce append-only semantics at the ORM layer."""
    for obj in session.dirty:
        if isinstance(obj, SecurityAuditLog):
            raise AuditLogImmutableError("SecurityAuditLog records are append-only.")
    for obj in session.deleted:
        if isinstance(obj, SecurityAuditLog):
            raise AuditLogImmutableError("SecurityAuditLog records cannot be deleted.")


@event.listens_for(Session, "do_orm_execute")
def _prevent_bulk_audit_log_mutation(execute_state: ORMExecuteState) -> None:
    """Block bulk SQL UPDATE/DELETE statements on SecurityAuditLog via Session."""
    if not (execute_state.is_update or execute_state.is_delete):
        return
    statement = execute_state.statement
    table = getattr(statement, "table", None)
    if table is not None and table.name == SecurityAuditLog.__tablename__:
        raise AuditLogImmutableError("Bulk UPDATE/DELETE on SecurityAuditLog is forbidden.")
