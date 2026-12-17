"""ExecutionJob ORM model for PostgreSQL-backed durable orchestration."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

_JSON_VARIANT = JSON().with_variant(JSONB, "postgresql")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ExecutionJob(Base):
    """Persistent durable background job with lease ownership and retry state."""

    __tablename__ = "execution_jobs"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_execution_jobs_attempts_nonneg"),
        CheckConstraint("max_attempts >= 1", name="ck_execution_jobs_max_attempts_pos"),
        CheckConstraint(
            "status IN ('queued','scheduled','running','retrying',"
            "'succeeded','failed','cancelled','dead_letter')",
            name="ck_execution_jobs_status_valid",
        ),
        Index(
            "ix_execution_jobs_claimable",
            "status",
            "scheduled_at",
            "priority",
        ),
        Index(
            "ix_execution_jobs_org_status_created",
            "organization_id",
            "status",
            "created_at",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_execution_jobs_org_idempotency",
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
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="queued",
        index=True,
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(
        _JSON_VARIANT,
        nullable=False,
        default=dict,
    )
    result_reference: Mapped[dict[str, Any] | None] = mapped_column(
        _JSON_VARIANT,
        nullable=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        index=True,
    )
    worker_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        index=True,
    )
    lease_token_hash: Mapped[bytes | None] = mapped_column(
        LargeBinary(32),
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
    )
    last_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )


class WorkerHeartbeat(Base):
    """Persistent liveness record for each DurableWorker process."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running", index=True)
    active_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_concurrent_jobs: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )
