"""Pydantic schemas for Evaluation Datasets, Cases, Runs, Results, and Metrics."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.evaluations.deterministic import DeterministicAssertions
from app.evaluations.judge import JudgeConfig
from app.evaluations.taxonomy import FailureCategory


class EvaluationDatasetCreateRequest(BaseModel):
    """Request body for creating version 1 of an EvaluationDataset."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    description: str | None = Field(default=None, max_length=2000)


class EvaluationDatasetVersionRequest(BaseModel):
    """Request body for creating a new version of an existing dataset."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=2000)
    copy_from_version: int | None = Field(default=None, ge=1)


class EvaluationDatasetResponse(BaseModel):
    """Response representation of an EvaluationDataset."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    version: int
    description: str | None
    is_immutable: bool
    case_count: int = 0
    created_at: datetime
    updated_at: datetime


class EvaluationDatasetListResponse(BaseModel):
    """Paginated list of EvaluationDatasets."""

    items: list[EvaluationDatasetResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class EvaluationCaseCreateRequest(BaseModel):
    """Request body for adding a case to an EvaluationDataset."""

    model_config = ConfigDict(extra="forbid")

    case_key: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    input_prompt: str = Field(min_length=1, max_length=32000)
    input_context: dict[str, Any] = Field(default_factory=dict)
    expected_output: dict[str, Any] | None = None
    assertions: DeterministicAssertions = Field(default_factory=DeterministicAssertions)


class EvaluationCaseUpdateRequest(BaseModel):
    """Request body for updating a case in a mutable dataset."""

    model_config = ConfigDict(extra="forbid")

    input_prompt: str | None = Field(default=None, min_length=1, max_length=32000)
    input_context: dict[str, Any] | None = None
    expected_output: dict[str, Any] | None = None
    assertions: DeterministicAssertions | None = None


class EvaluationCaseResponse(BaseModel):
    """Response representation of an EvaluationCase."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    case_key: str
    input_prompt: str
    input_context: dict[str, Any]
    expected_output: dict[str, Any] | None
    assertions: DeterministicAssertions
    created_at: datetime
    updated_at: datetime


class EvaluationCaseListResponse(BaseModel):
    """Paginated list of EvaluationCases."""

    items: list[EvaluationCaseResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class EvaluatorConfig(BaseModel):
    """Configuration for an EvaluationRun."""

    model_config = ConfigDict(extra="forbid")

    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    suite_token_budget: int | None = Field(default=None, ge=1, le=500_000)
    suite_deadline_seconds: int = Field(default=120, ge=1, le=300)


class EvaluationRunCreateRequest(BaseModel):
    """Request body for triggering a reproducible EvaluationRun."""

    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    agent_id: uuid.UUID
    evaluator_config: EvaluatorConfig = Field(default_factory=EvaluatorConfig)


class EvaluationResultResponse(BaseModel):
    """Per-case evaluation result."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    evaluation_run_id: uuid.UUID
    case_id: uuid.UUID
    agent_run_id: uuid.UUID | None
    trace_id: str | None
    passed: bool
    score: Decimal | None
    failure_category: str | None
    details: dict[str, Any]
    created_at: datetime


class EvaluationRunSummaryResponse(BaseModel):
    """Summary representation of an EvaluationRun."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    agent_id: uuid.UUID
    status: Literal[
        "pending",
        "running",
        "completed",
        "partial_failure",
        "failed",
        "timed_out",
    ]
    dataset_version: int
    agent_snapshot: dict[str, Any]
    evaluator_config: dict[str, Any]
    total_cases: int
    completed_cases: int
    passed_cases: int
    failed_cases: int
    pass_rate: float
    total_tokens: int
    costs_by_currency: list[dict[str, Any]]
    error_message: str | None
    recovery_count: int = 0
    started_at: datetime | None
    deadline_at: datetime | None = None
    completed_at: datetime | None
    created_at: datetime


class EvaluationRunDetailResponse(EvaluationRunSummaryResponse):
    """Detailed EvaluationRun including per-case results."""

    results: list[EvaluationResultResponse] = Field(default_factory=list)


class EvaluationRunListResponse(BaseModel):
    """Paginated list of EvaluationRuns."""

    items: list[EvaluationRunSummaryResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class FailureCategoryCount(BaseModel):
    """Count of evaluation results per canonical FailureCategory."""

    failure_category: FailureCategory | str
    count: int = Field(ge=0)


class AgentEvaluationMetricsResponse(BaseModel):
    """Aggregated evaluation quality and failure-taxonomy metrics for an agent."""

    agent_id: uuid.UUID
    total_evaluation_runs: int = Field(ge=0)
    total_cases_evaluated: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)
    pass_rate: float = Field(ge=0.0, le=1.0)
    avg_score: Decimal | None = None
    failure_breakdown: list[FailureCategoryCount] = Field(default_factory=list)
