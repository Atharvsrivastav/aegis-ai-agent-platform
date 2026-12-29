"""Service operations for executing and querying AgentRuns with telemetry."""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import redact_sensitive_data
from app.models.agent import AgentRun
from app.models.observability import ExecutionSpan, ExecutionTrace
from app.models.provider import ProviderConnection
from app.runtime.executor import AgentExecutor
from app.runtime.providers import ProviderConfigurationError
from app.runtime.schemas import AgentConfiguration, ExecutionResult, RunError
from app.schemas.agent import AgentRunCreateRequest
from app.services.agent_service import get_agent
from app.services.provider_service import resolve_connection_runtime_auth
from app.telemetry.pricing import CostBreakdown, calculate_cost_for_execution
from app.telemetry.tracer import ExecutionTracer
from app.tools.guard import ToolGuard


class AgentRunNotFoundError(Exception):
    """Raised when an AgentRun cannot be found."""


async def execute_agent_run(
    db: Session,
    settings: Settings,
    payload: AgentRunCreateRequest,
    *,
    organization_id: uuid.UUID,
    timeout_override_seconds: float | None = None,
    max_total_tokens_override: int | None = None,
    on_run_created: Callable[[uuid.UUID], None] | None = None,
) -> AgentRun:
    """Create, execute, and persist an AgentRun alongside its ExecutionTrace and spans."""
    if len(payload.input.prompt) > settings.max_input_chars:
        raise ValueError(
            f"Prompt length exceeds maximum of {settings.max_input_chars} characters."
        )

    agent = get_agent(db, payload.agent_id, organization_id=organization_id)
    config = AgentConfiguration.model_validate(agent.configuration)

    raw_input = payload.input.model_dump(mode="json")
    persisted_input = (
        redact_sensitive_data(raw_input) if settings.redact_persisted_secrets else raw_input
    )
    run = AgentRun(
        organization_id=organization_id,
        agent_id=agent.id,
        status="pending",
        input=persisted_input,
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    run.status = "running"
    run.started_at = datetime.now(UTC)
    db.commit()
    db.refresh(run)
    if on_run_created is not None:
        on_run_created(run.id)

    tracer = ExecutionTracer()
    tool_guard = ToolGuard(
        db=db,
        organization_id=organization_id,
        agent_id=agent.id,
        run_id=run.id,
        tracer=tracer,
    )
    provider_credentials: dict[str, str] | None = None
    provider_config: dict[str, Any] | None = None
    if agent.provider_connection_id is not None:
        conn = db.scalar(
            select(ProviderConnection).where(
                ProviderConnection.id == agent.provider_connection_id,
                ProviderConnection.organization_id == agent.organization_id,
            )
        )
        if conn is None:
            result = ExecutionResult(
                status="failed",
                error=RunError(
                    category="provider_auth_error",
                    message="Configured provider connection was not found.",
                    retryable=False,
                ),
            )
            conn_error = True
        else:
            try:
                provider_credentials, provider_config = resolve_connection_runtime_auth(
                    conn, settings
                )
                conn_error = False
            except ProviderConfigurationError as exc:
                result = ExecutionResult(
                    status="failed",
                    error=RunError(
                        category="provider_auth_error",
                        message=str(exc),
                        retryable=False,
                    ),
                )
                conn_error = True
    else:
        conn_error = False

    executor = AgentExecutor(settings)
    if not conn_error:
        try:
            result = await executor.execute(
                model_provider=agent.model_provider,
                model_name=agent.model_name,
                system_prompt=agent.system_prompt,
                config=config,
                prompt=payload.input.prompt,
                context=payload.input.context,
                tracer=tracer,
                tool_guard=tool_guard,
                timeout_override_seconds=timeout_override_seconds,
                max_total_tokens_override=max_total_tokens_override,
                provider_credentials=provider_credentials,
                provider_config=provider_config,
            )
        except asyncio.CancelledError:
            db.rollback()
            run.status = "failed"
            run.error = {
                "category": "timeout",
                "message": "Agent execution was cancelled.",
                "retryable": True,
            }
            run.completed_at = datetime.now(UTC)
            db.commit()
            raise
        except Exception:
            db.rollback()
            result = ExecutionResult(
                status="failed",
                error=RunError(
                    category="internal_error",
                    message="Agent execution failed unexpectedly.",
                    retryable=False,
                ),
            )

    cost_breakdown = CostBreakdown()
    if result.token_usage is not None:
        with tracer.span(
            "cost_calculation",
            metadata={"provider": agent.model_provider, "model": agent.model_name},
        ) as cost_meta:
            cost_breakdown = calculate_cost_for_execution(
                db,
                provider=agent.model_provider,
                model_name=agent.model_name,
                input_tokens=result.token_usage.input_tokens,
                output_tokens=result.token_usage.output_tokens,
            )
            cost_meta["pricing_version"] = cost_breakdown.pricing_version
            cost_meta["cost_available"] = cost_breakdown.total_estimated_cost is not None

    with tracer.span("database_persistence"):
        raw_output = result.output.model_dump(mode="json") if result.output else None
        raw_error = result.error.model_dump(mode="json") if result.error else None
        run.status = result.status
        run.output = (
            redact_sensitive_data(raw_output)
            if settings.redact_persisted_secrets and raw_output is not None
            else raw_output
        )
        run.error = (
            redact_sensitive_data(raw_error)
            if settings.redact_persisted_secrets and raw_error is not None
            else raw_error
        )
        run.token_usage = (
            result.token_usage.model_dump(mode="json") if result.token_usage else None
        )
        run.estimated_cost = (
            cost_breakdown.total_estimated_cost
            if cost_breakdown.total_estimated_cost is not None
            else result.estimated_cost
        )
        run.completed_at = datetime.now(UTC)

    root_status: Literal["ok", "error"] = (
        "ok" if result.status == "completed" else "error"
    )
    ended_at, total_duration_ms, spans = tracer.finalize_root_span(
        status=root_status,
        metadata={"run_status": result.status},
    )

    input_tokens = result.token_usage.input_tokens if result.token_usage else 0
    output_tokens = result.token_usage.output_tokens if result.token_usage else 0
    total_tokens = result.token_usage.total_tokens if result.token_usage else 0

    trace = ExecutionTrace(
        organization_id=organization_id,
        trace_id=tracer.trace_id,
        run_id=run.id,
        agent_id=agent.id,
        provider=agent.model_provider,
        model=agent.model_name,
        status=result.status,
        started_at=tracer.started_at,
        ended_at=ended_at,
        duration_ms=total_duration_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        error_category=result.error.category if result.error else None,
        retry_count=0,
        pricing_source=cost_breakdown.pricing_source,
        pricing_version=cost_breakdown.pricing_version,
        estimated_input_cost=cost_breakdown.estimated_input_cost,
        estimated_output_cost=cost_breakdown.estimated_output_cost,
        total_estimated_cost=cost_breakdown.total_estimated_cost,
        currency=cost_breakdown.currency,
        metadata_={"agent_name": agent.name, "environment": settings.environment},
    )
    db.add(trace)
    for span in spans:
        db.add(
            ExecutionSpan(
                span_id=span.span_id,
                parent_span_id=span.parent_span_id,
                trace_id=span.trace_id,
                operation_name=span.operation_name,
                started_at=span.started_at,
                ended_at=span.ended_at,
                duration_ms=span.duration_ms,
                status=span.status,
                metadata_=span.metadata,
            )
        )

    db.commit()
    db.refresh(run)
    return run


def get_run(
    db: Session,
    run_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
) -> AgentRun:
    """Fetch an organization-scoped AgentRun by ID or raise AgentRunNotFoundError."""
    run = db.scalar(
        select(AgentRun).where(
            AgentRun.id == run_id,
            AgentRun.organization_id == organization_id,
        )
    )
    if run is None:
        raise AgentRunNotFoundError(f"AgentRun '{run_id}' not found.")
    return run


def list_runs_for_agent(
    db: Session,
    agent_id: uuid.UUID,
    *,
    organization_id: uuid.UUID,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[AgentRun], int]:
    """Return a paginated list of AgentRuns for an organization-owned agent."""
    get_agent(db, agent_id, organization_id=organization_id)
    total: int = (
        db.scalar(
            select(func.count())
            .select_from(AgentRun)
            .where(
                AgentRun.agent_id == agent_id,
                AgentRun.organization_id == organization_id,
            )
        )
        or 0
    )
    items = list(
        db.scalars(
            select(AgentRun)
            .where(
                AgentRun.agent_id == agent_id,
                AgentRun.organization_id == organization_id,
            )
            .order_by(AgentRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total
