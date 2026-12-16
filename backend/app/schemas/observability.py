"""Pydantic schemas for Observability & Cost Intelligence endpoints."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionSpanResponse(BaseModel):
    """Serialized ExecutionSpan record."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    span_id: str
    parent_span_id: str | None
    trace_id: str
    operation_name: str
    started_at: datetime
    ended_at: datetime
    duration_ms: float
    status: str
    metadata: dict[str, Any] = Field(validation_alias="metadata_")


class ExecutionTraceSummary(BaseModel):
    """Summary representation of an ExecutionTrace without spans."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    trace_id: str
    run_id: uuid.UUID
    agent_id: uuid.UUID
    provider: str
    model: str
    status: str
    started_at: datetime
    ended_at: datetime | None
    duration_ms: float
    input_tokens: int
    output_tokens: int
    total_tokens: int
    error_category: str | None
    retry_count: int
    pricing_source: str | None
    pricing_version: str | None
    estimated_input_cost: Decimal | None
    estimated_output_cost: Decimal | None
    total_estimated_cost: Decimal | None
    currency: str
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    created_at: datetime


class ExecutionTraceDetail(ExecutionTraceSummary):
    """Full ExecutionTrace including ordered ExecutionSpans."""

    spans: list[ExecutionSpanResponse] = Field(default_factory=list)


class ObservabilityRunListResponse(BaseModel):
    """Paginated list of traced agent runs."""

    items: list[ExecutionTraceSummary]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class CurrencyCostSummary(BaseModel):
    """Partial cost aggregation scoped to a single currency."""

    currency: str
    priced_executions: int = Field(ge=0)
    priced_successful_executions: int = Field(ge=0)
    total_estimated_cost: Decimal
    cost_per_priced_successful_execution: Decimal | None = None


class ReliabilityMetricsResponse(BaseModel):
    """Aggregated reliability, latency, token, and currency-safe cost metrics."""

    total_executions: int = Field(ge=0)
    successful_executions: int = Field(ge=0)
    failed_executions: int = Field(ge=0)
    timeout_count: int = Field(ge=0)
    success_rate: float = Field(ge=0.0, le=1.0)
    failure_rate: float = Field(ge=0.0, le=1.0)
    avg_latency_ms: float | None = None
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    total_tokens: int = Field(ge=0)
    avg_tokens_per_execution: float | None = None
    priced_executions: int = Field(ge=0)
    unpriced_executions: int = Field(ge=0)
    priced_successful_executions: int = Field(ge=0)
    costs_by_currency: list[CurrencyCostSummary] = Field(default_factory=list)
    total_estimated_cost: Decimal | None = None
    cost_per_priced_successful_execution: Decimal | None = None
    currency: str | None = None


class CostBreakdownItem(BaseModel):
    """Cost & token breakdown grouped by provider, model, and pricing version."""

    provider: str
    model: str
    pricing_version: str | None
    currency: str
    run_count: int = Field(ge=0)
    priced_run_count: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    total_estimated_cost: Decimal | None = None


class CostSummaryResponse(BaseModel):
    """Aggregated currency-safe cost intelligence breakdown."""

    items: list[CostBreakdownItem]
    totals_by_currency: list[CurrencyCostSummary] = Field(default_factory=list)
    total_estimated_cost: Decimal | None = None
    total_tokens: int = Field(ge=0)
    priced_executions: int = Field(ge=0)
    unpriced_executions: int = Field(ge=0)
    currency: str | None = None


class ObservabilityHealthResponse(BaseModel):
    """Health status for the observability subsystem."""

    status: Literal["ok"]
    traces_count: int = Field(ge=0)
    spans_count: int = Field(ge=0)
    active_pricing_rules: int = Field(ge=0)
    timestamp: datetime
