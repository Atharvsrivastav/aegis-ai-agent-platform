"""Pydantic v2 schemas for durable ExecutionJob submission and inspection."""

import json
import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.orchestration.states import JobStatus
from app.schemas.evaluation import EvaluatorConfig

JobType = Literal[
    "agent_execution",
    "evaluation_execution",
    "alert_evaluation",
    "webhook_delivery",
    "retention_cleanup",
]

_MAX_JOB_CONTEXT_BYTES = 16_384


class AgentExecutionJobPayload(BaseModel):
    """Validated payload for an agent_execution job (identifiers + input only)."""

    model_config = ConfigDict(extra="forbid")

    agent_id: uuid.UUID
    prompt: str = Field(..., min_length=1, max_length=32_000)
    context: dict[str, Any] = Field(default_factory=dict)
    timeout_override_seconds: float | None = Field(default=None, gt=0.0, le=300.0)
    max_total_tokens_override: int | None = Field(default=None, ge=1, le=128_000)

    @model_validator(mode="after")
    def validate_context_size(self) -> Self:
        """Enforce bounded UTF-8 serialized context size."""
        serialized = json.dumps(
            self.context,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        if len(serialized.encode("utf-8")) > _MAX_JOB_CONTEXT_BYTES:
            raise ValueError(
                f"Job context exceeds maximum of {_MAX_JOB_CONTEXT_BYTES} UTF-8 bytes."
            )
        return self


class EvaluationExecutionJobPayload(BaseModel):
    """Validated payload for an evaluation_execution job."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    agent_id: uuid.UUID
    evaluator_config: EvaluatorConfig = Field(default_factory=EvaluatorConfig)


class JobSubmitRequest(BaseModel):
    """Request body for POST /api/v1/jobs."""

    model_config = ConfigDict(extra="forbid")

    job_type: JobType
    payload: dict[str, Any]
    priority: int = Field(default=0, ge=-100, le=100)
    max_attempts: int = Field(default=3, ge=1, le=10)
    scheduled_at: datetime | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_typed_payload(self) -> Self:
        """Strictly validate job payload against the registered job_type schema."""
        parsed: BaseModel
        if self.job_type == "agent_execution":
            parsed = AgentExecutionJobPayload.model_validate(self.payload)
        elif self.job_type == "evaluation_execution":
            parsed = EvaluationExecutionJobPayload.model_validate(self.payload)
        elif self.job_type == "alert_evaluation":
            parsed = AlertEvaluationJobPayload.model_validate(self.payload)
        elif self.job_type == "webhook_delivery":
            parsed = WebhookDeliveryJobPayload.model_validate(self.payload)
        else:
            parsed = RetentionCleanupJobPayload.model_validate(self.payload)
        self.payload = parsed.model_dump(mode="json")
        return self


class AlertEvaluationJobPayload(BaseModel):
    """Validated payload for an alert_evaluation job."""

    model_config = ConfigDict(extra="forbid")

    rule_id: uuid.UUID


class WebhookDeliveryJobPayload(BaseModel):
    """Validated payload for a webhook_delivery job."""

    model_config = ConfigDict(extra="forbid")

    delivery_id: uuid.UUID


class RetentionCleanupJobPayload(BaseModel):
    """Validated payload for a retention_cleanup job."""

    model_config = ConfigDict(extra="forbid")

    rate_limit_retention_hours: int = Field(default=24, ge=1, le=8760)


class JobSubmitResponse(BaseModel):
    """202 Accepted response for durable job submission."""

    job_id: uuid.UUID
    status: JobStatus
    status_url: str
    created_at: datetime


class JobResponse(BaseModel):
    """Full durable job inspection response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_type: str
    status: str
    priority: int
    payload: dict[str, Any]
    result_reference: dict[str, Any] | None
    attempts: int
    max_attempts: int
    scheduled_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    failed_at: datetime | None
    cancelled_at: datetime | None
    cancel_requested: bool
    heartbeat_at: datetime | None
    lease_expires_at: datetime | None
    worker_id: str | None
    idempotency_key: str | None
    last_error_category: str | None
    last_error_message: str | None
    created_at: datetime
    updated_at: datetime


class JobListResponse(BaseModel):
    """Paginated list of durable jobs."""

    items: list[JobResponse]
    total: int
    limit: int
    offset: int


class JobMetricsResponse(BaseModel):
    """Operational observability summary for durable orchestration."""

    total_jobs: int
    queued: int
    scheduled: int
    running: int
    retrying: int
    succeeded: int
    failed: int
    cancelled: int
    dead_letter: int
    queue_depth: int
    total_retries: int
    active_workers: int
    expired_leases: int
    avg_queue_wait_ms: float | None
    avg_execution_duration_ms: float | None


class WorkerHeartbeatResponse(BaseModel):
    """Persisted worker liveness record."""

    model_config = ConfigDict(from_attributes=True)

    worker_id: str
    status: str
    active_jobs: int
    max_concurrent_jobs: int
    started_at: datetime
    last_heartbeat_at: datetime
    updated_at: datetime


class WorkerFleetResponse(BaseModel):
    """Worker fleet liveness summary."""

    healthy_workers: int
    stale_after_seconds: int
    workers: list[WorkerHeartbeatResponse]
