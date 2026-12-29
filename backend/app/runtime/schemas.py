"""Runtime schemas for agent configuration, structured output, usage, and errors."""

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.runtime.provider_registry import ProviderId

ModelProvider = ProviderId
RunStatus = Literal["pending", "running", "completed", "failed", "timed_out"]
ErrorCategory = Literal[
    "timeout",
    "budget_exceeded",
    "validation_error",
    "tool_permission_denied",
    "provider_auth_error",
    "provider_error",
    "internal_error",
]


class AgentConfiguration(BaseModel):
    """Typed execution configuration for an AgentDefinition."""

    model_config = ConfigDict(extra="forbid")

    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, ge=1, le=16384)
    max_total_tokens: int = Field(default=4096, ge=1, le=128000)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    test_behavior: (
        Literal["normal", "slow", "error", "invalid_json", "high_tokens", "tool_call"]
        | None
    ) = None


class StructuredAgentOutput(BaseModel):
    """Validated structured output returned by an agent run."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    """Token counts recorded for an execution."""

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class RunError(BaseModel):
    """Classified, sanitized execution failure details."""

    category: ErrorCategory
    message: str = Field(min_length=1, max_length=1000)
    retryable: bool = False


class ExecutionResult(BaseModel):
    """Outcome of a single bounded agent execution."""

    status: Literal["completed", "failed", "timed_out"]
    output: StructuredAgentOutput | None = None
    error: RunError | None = None
    token_usage: TokenUsage | None = None
    estimated_cost: Decimal | None = None
