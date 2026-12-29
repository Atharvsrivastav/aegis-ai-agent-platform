"""Pydantic schemas for AgentDefinition and AgentRun API endpoints."""

import json
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.runtime.schemas import (
    AgentConfiguration,
    ModelProvider,
    RunError,
    RunStatus,
    StructuredAgentOutput,
    TokenUsage,
)


class AgentCreateRequest(BaseModel):
    """Request body for registering a new AgentDefinition."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    description: str | None = Field(default=None, max_length=2000)
    model_provider: ModelProvider
    model_name: str = Field(min_length=1, max_length=120)
    provider_connection_id: uuid.UUID | None = None
    system_prompt: str = Field(min_length=1, max_length=16000)
    configuration: AgentConfiguration = Field(default_factory=AgentConfiguration)

    @model_validator(mode="after")
    def validate_provider_configuration(self) -> Self:
        """Disallow test_behavior on non-test providers."""
        if (
            self.model_provider != "test"
            and self.configuration.test_behavior is not None
        ):
            raise ValueError(
                "test_behavior is only supported when model_provider is 'test'."
            )
        return self


class AgentResponse(BaseModel):
    """Response representation of an AgentDefinition."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    model_provider: str
    model_name: str
    provider_connection_id: uuid.UUID | None = None
    validation_status: str = "unvalidated"
    system_prompt: str
    configuration: AgentConfiguration
    created_at: datetime
    updated_at: datetime


class AgentUpdateRequest(BaseModel):
    """Partial update payload for an existing AgentDefinition."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=2000)
    model_provider: ModelProvider | None = None
    model_name: str | None = Field(default=None, min_length=1, max_length=120)
    provider_connection_id: uuid.UUID | None = None
    system_prompt: str | None = Field(default=None, min_length=1, max_length=16000)
    configuration: AgentConfiguration | None = None


class AgentListResponse(BaseModel):
    """Paginated list of AgentDefinitions."""

    items: list[AgentResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)


class AgentRunInput(BaseModel):
    """Structured input payload for an agent run."""

    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=32000)
    context: dict[str, Any] = Field(default_factory=dict)

    @field_validator("context")
    @classmethod
    def validate_context_size(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Bound serialized UTF-8 byte length deterministically."""
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        if len(serialized.encode("utf-8")) > 32_000:
            raise ValueError("Run context exceeds maximum serialized size of 32000 bytes.")
        return value


class AgentRunCreateRequest(BaseModel):
    """Request body for executing an agent run."""

    model_config = ConfigDict(extra="forbid")

    agent_id: uuid.UUID
    input: AgentRunInput


class AgentRunResponse(BaseModel):
    """Response representation of an AgentRun."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID
    status: RunStatus
    input: AgentRunInput
    output: StructuredAgentOutput | None = None
    error: RunError | None = None
    token_usage: TokenUsage | None = None
    estimated_cost: Decimal | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class AgentRunListResponse(BaseModel):
    """Paginated list of AgentRuns."""

    items: list[AgentRunResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1)
    offset: int = Field(ge=0)
