"""Observability and cost-intelligence ORM models."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

_JSON_VARIANT = JSON().with_variant(JSONB, "postgresql")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ExecutionTrace(Base):
    """Persistent execution trace for a single AgentRun."""

    __tablename__ = "execution_traces"
    __table_args__ = (
        Index("ix_execution_traces_agent_started", "agent_id", "started_at"),
        Index("ix_execution_traces_org_started", "organization_id", "started_at"),
        Index("ix_execution_traces_provider_model", "provider", "model"),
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
    trace_id: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("agent_runs.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
        index=True,
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("agent_definitions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pricing_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pricing_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    estimated_input_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 6),
        nullable=True,
    )
    estimated_output_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 6),
        nullable=True,
    )
    total_estimated_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 6),
        nullable=True,
    )
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _JSON_VARIANT,
        nullable=False,
        default=dict,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )

    spans: Mapped[list["ExecutionSpan"]] = relationship(
        "ExecutionSpan",
        back_populates="trace",
        cascade="all, delete-orphan",
        order_by="ExecutionSpan.started_at.asc()",
    )


class ExecutionSpan(Base):
    """Individual operation span within an ExecutionTrace."""

    __tablename__ = "execution_spans"
    __table_args__ = (
        Index("ix_execution_spans_trace_started", "trace_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    span_id: Mapped[str] = mapped_column(
        String(32),
        unique=True,
        nullable=False,
        index=True,
    )
    parent_span_id: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        index=True,
    )
    trace_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("execution_traces.trace_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    operation_name: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        _JSON_VARIANT,
        nullable=False,
        default=dict,
    )

    trace: Mapped[ExecutionTrace] = relationship(
        "ExecutionTrace",
        back_populates="spans",
    )


class ModelPricing(Base):
    """Versioned model pricing catalog for auditable cost estimation."""

    __tablename__ = "model_pricings"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "model_name",
            "pricing_version",
            name="uq_model_pricing_provider_model_version",
        ),
        Index(
            "ix_model_pricings_lookup",
            "provider",
            "model_name",
            "is_active",
            "effective_from",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    pricing_version: Mapped[str] = mapped_column(String(64), nullable=False)
    pricing_source: Mapped[str] = mapped_column(String(64), nullable=False)
    input_cost_per_1m_tokens: Mapped[Decimal] = mapped_column(
        Numeric(12, 6),
        nullable=False,
    )
    output_cost_per_1m_tokens: Mapped[Decimal] = mapped_column(
        Numeric(12, 6),
        nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
